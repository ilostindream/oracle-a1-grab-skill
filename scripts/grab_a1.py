#!/usr/bin/env python3
"""Retry launching an Oracle Cloud Always Free A1 instance until capacity frees up.

One attempt per invocation with --once (driven by a systemd timer), or loop
mode with INTERVAL seconds between attempts. Capacity errors retry, 429 backs
off longer in the wrapper. Writes result.json on success.

Configuration is via environment variables; see config.example.env.
No personal values are baked in: region comes from your OCI config file,
instance name / shape / subnet / SSH key come from the environment.

Exit codes: 0 success/already exists, 1 fatal (400/401/403/404, stop timer),
2 retryable (capacity/429/network), 3 unexpected exception (marker in wrapper).
"""
import json
import os
import random
import re
import sys
import time
import traceback
import uuid
from datetime import datetime, timezone
from pathlib import Path

try:
    import oci
except ImportError:  # allow offline unit tests of the pure helpers
    oci = None

BASE = Path(os.environ.get(
    "STATE_DIR", Path(__file__).resolve().parent.parent))
CONFIG = Path(os.environ.get("OCI_CONFIG", BASE / "oci" / "config"))
LOG = BASE / "grab_a1.log"
RESULT = BASE / "result.json"
CACHE = BASE / "discover_cache.json"
CACHE_TTL = 7 * 24 * 3600  # rediscover AD/subnet/image weekly

DISPLAY_NAME = os.environ.get("INSTANCE_NAME", "oracle-a1-1")
SHAPE = os.environ.get("SHAPE", "VM.Standard.A1.Flex")
OCPUS = float(os.environ.get("OCPUS", "2"))
MEMORY_GB = float(os.environ.get("MEMORY_GB", "12"))
SUBNET_NAME = os.environ.get("SUBNET_NAME", "")   # display name, or set SUBNET_ID
SUBNET_ID = os.environ.get("SUBNET_ID", "")
AD_NAME = os.environ.get("AD_NAME", "")           # empty = first AD in region
IMAGE_OS = os.environ.get("IMAGE_OS", "Canonical Ubuntu")
BOOT_VOLUME_GB = os.environ.get("BOOT_VOLUME_GB", "")  # empty = image default
INTERVAL = int(os.environ.get("INTERVAL_SECONDS", "150"))


def ssh_pubkey():
    key = os.environ.get("SSH_PUBKEY", "").strip()
    if key:
        return key
    path = os.environ.get("SSH_PUBKEY_FILE", "")
    if path:
        return Path(path).expanduser().read_text().strip()
    raise RuntimeError("set SSH_PUBKEY or SSH_PUBKEY_FILE in config.env")


def classify_error(status, message):
    """Map an OCI ServiceError to an action: fatal / backoff / capacity / retry."""
    msg = (message or "").lower()
    if status in (400, 401, 403, 404):
        return "fatal"
    if status == 429:
        return "backoff"
    if "capacity" in msg:
        return "capacity"
    return "retry"


def match_existing(instances, display_name):
    """First live instance with our display name, or None.

    TERMINATED/TERMINATING instances do not count: a deleted instance with
    the same name must not block (or fake) a fresh launch.
    """
    live = [i for i in instances
            if i.display_name == display_name
            and i.lifecycle_state not in ("TERMINATED", "TERMINATING")]
    return live[0] if live else None


def log(msg):
    line = f"{datetime.now(timezone.utc).isoformat()} {msg}"
    print(line, flush=True)
    with LOG.open("a") as f:
        f.write(line + "\n")


def write_result(payload):
    """Atomic result.json write: temp file + rename."""
    tmp = RESULT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, RESULT)


def discover(compute, network, identity, tenancy, force=False):
    if CACHE.exists() and not force:
        try:
            c = json.loads(CACHE.read_text())
            age = time.time() - float(c.get("cached_at", 0))
            if age < CACHE_TTL:
                class Obj: pass
                subnet, image = Obj(), Obj()
                subnet.id, subnet.display_name = c["subnet_id"], c["subnet_name"]
                image.id, image.display_name = c["image_id"], c["image_name"]
                return c["ad"], subnet, image
            log(f"discover cache expired (age {int(age)}s), refreshing")
        except Exception as e:
            log(f"discover cache unreadable ({type(e).__name__}), refreshing")
    ads = identity.list_availability_domains(tenancy).data
    ad = AD_NAME or ads[0].name
    if SUBNET_ID:
        subnet = network.get_subnet(SUBNET_ID).data
    else:
        if not SUBNET_NAME:
            raise RuntimeError("set SUBNET_NAME or SUBNET_ID in config.env")
        subnets = oci.pagination.list_call_get_all_results(
            network.list_subnets, tenancy).data
        subnet = next((s for s in subnets if s.display_name == SUBNET_NAME), None)
        if subnet is None:
            raise RuntimeError(
                f"subnet {SUBNET_NAME} not found; "
                f"have {[s.display_name for s in subnets]}")
    images = oci.pagination.list_call_get_all_results(
        compute.list_images, tenancy, operating_system=IMAGE_OS,
        shape=SHAPE, sort_by="TIMECREATED", sort_order="DESC").data
    arm = [i for i in images if "aarch64" in i.display_name]
    if not arm:
        raise RuntimeError(f"no aarch64 {IMAGE_OS} image found for {SHAPE}")
    # Prefer highest OS version; non-Minimal within that version.
    def ver(i):
        m = re.search(r"(\d+)\.(\d+)", i.display_name)
        return (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    top = max(ver(i) for i in arm)
    cand = [i for i in arm if ver(i) == top]
    image = next((i for i in cand if "Minimal" not in i.display_name), cand[0])
    tmp = CACHE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"ad": ad, "subnet_id": subnet.id,
        "subnet_name": subnet.display_name, "image_id": image.id,
        "image_name": image.display_name, "cached_at": time.time()}, indent=2))
    os.replace(tmp, CACHE)
    return ad, subnet, image


def existing_instance(compute, tenancy):
    """Live instance with our display name, across all pages. None if absent."""
    insts = oci.pagination.list_call_get_all_results(
        compute.list_instances, tenancy).data
    return match_existing(insts, DISPLAY_NAME)


def public_ip(compute, network, tenancy, instance_id, tries=4):
    """Best-effort public IPv4 lookup; None if not assigned yet."""
    for n in range(tries):
        try:
            atts = oci.pagination.list_call_get_all_results(
                compute.list_vnic_attachments, tenancy,
                instance_id=instance_id).data
            for att in atts:
                if att.vnic_id:
                    ip = network.get_vnic(att.vnic_id).data.public_ip
                    if ip:
                        return ip
        except Exception as e:
            log(f"public ip lookup failed: {type(e).__name__} {str(e)[:120]}")
            return None
        if n < tries - 1:
            time.sleep(5)
    return None


def main():
    if oci is None:
        log("fatal: oci SDK not installed (pip install oci)")
        return 1
    once = "--once" in sys.argv
    try:
        pubkey = ssh_pubkey()
        cfg = oci.config.from_file(str(CONFIG))
    except Exception as e:
        log(f"fatal config error: {type(e).__name__} {str(e)[:160]}")
        return 1
    tenancy = cfg["tenancy"]
    compute = oci.core.ComputeClient(cfg, timeout=(10, 30))
    network = oci.core.VirtualNetworkClient(cfg, timeout=(10, 30))
    identity = oci.identity.IdentityClient(cfg, timeout=(10, 30))

    attempt = 0
    refreshed_after_400 = False
    force_discover = False
    while True:
        attempt += 1
        # Discover (cached, 7-day TTL; force-refresh once after a 400).
        while True:
            try:
                ad, subnet, image = discover(
                    compute, network, identity, tenancy,
                    force=force_discover)
                force_discover = False
                break
            except oci.exceptions.ServiceError as e:
                log(f"attempt {attempt}: {e.status} {e.code} discover {(e.message or '')[:160]}")
                if classify_error(e.status, e.message) == "fatal":
                    log("fatal config/auth error, stopping")
                    return 1
                if once:
                    return 2
                time.sleep(600 if e.status == 429 else 120)
            except Exception as e:
                log(f"discover failed: {type(e).__name__} {str(e)[:160]}")
                if once:
                    return 2
                time.sleep(120)
        log(f"AD={ad} subnet={subnet.display_name} image={image.display_name}")

        # Every round: really check for an existing instance before launching,
        # so a launch whose response was lost cannot create a duplicate.
        try:
            inst = existing_instance(compute, tenancy)
        except oci.exceptions.ServiceError as e:
            log(f"attempt {attempt}: {e.status} {e.code} existing-check {(e.message or '')[:160]}")
            if classify_error(e.status, e.message) == "fatal":
                log("fatal config/auth error, stopping")
                return 1
            if once:
                return 2
            time.sleep(600 if e.status == 429 else 120)
            continue
        except Exception as e:
            # Do not launch blind: retry next round instead of risking a dup.
            log(f"existing check failed, not launching: {type(e).__name__} {str(e)[:160]}")
            if once:
                return 2
            time.sleep(120)
            continue
        if inst:
            ip = public_ip(compute, network, tenancy, inst.id)
            log(f"existing check: found {inst.display_name} {inst.lifecycle_state} {inst.id} ip={ip}")
            write_result(
                {"status": "already_exists", "instance_id": inst.id,
                 "display_name": inst.display_name, "state": inst.lifecycle_state,
                 "public_ip": ip})
            return 0
        log(f"existing check: none found for {DISPLAY_NAME}")

        source = oci.core.models.InstanceSourceViaImageDetails(image_id=image.id)
        if BOOT_VOLUME_GB:
            source.boot_volume_size_in_gbs = int(BOOT_VOLUME_GB)
        details = oci.core.models.LaunchInstanceDetails(
            availability_domain=ad,
            compartment_id=tenancy,
            display_name=DISPLAY_NAME,
            shape=SHAPE,
            shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(
                ocpus=OCPUS, memory_in_gbs=MEMORY_GB),
            source_details=source,
            create_vnic_details=oci.core.models.CreateVnicDetails(
                subnet_id=subnet.id, assign_public_ip=True),
            metadata={"ssh_authorized_keys": pubkey},
        )
        try:
            # opc-retry-token dedupes SDK-internal retries of this request;
            # cross-round duplicates are prevented by the existing check above.
            resp = compute.launch_instance(
                details, opc_retry_token=str(uuid.uuid4()))
            inst = resp.data
            ip = public_ip(compute, network, tenancy, inst.id)
            log(f"SUCCESS attempt {attempt}: {inst.id} state={inst.lifecycle_state} ip={ip}")
            write_result(
                {"status": "launched", "instance_id": inst.id,
                 "display_name": inst.display_name, "state": inst.lifecycle_state,
                 "public_ip": ip, "ad": ad, "image": image.display_name,
                 "launched_at": datetime.now(timezone.utc).isoformat()})
            return 0
        except oci.exceptions.RequestException as e:
            log(f"attempt {attempt}: network error {str(e)[:160]}")
            if once:
                return 2
            time.sleep(120)
        except oci.exceptions.ServiceError as e:
            msg = (e.message or "")[:200]
            log(f"attempt {attempt}: {e.status} {e.code} {msg}")
            if e.status == 400 and not refreshed_after_400:
                # Possibly a stale cached image/subnet: refresh once, retry.
                refreshed_after_400 = True
                force_discover = True
                log("400 on launch: refreshing discover cache and retrying once")
                continue
            action = classify_error(e.status, msg)
            if action == "fatal":
                log("fatal config/auth error, stopping")
                return 1
            wait = {"backoff": 600,
                    "capacity": INTERVAL + random.randint(0, 30)}.get(action, 300)
            if once:
                return 2
            time.sleep(wait)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        # Never die silently: traceback summary goes to grab_a1.log.
        try:
            log("unexpected exception:\n" + traceback.format_exc()[-1500:])
        except Exception:
            traceback.print_exc()
        sys.exit(3)
