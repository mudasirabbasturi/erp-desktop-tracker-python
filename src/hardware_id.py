import hashlib
import platform
import socket
import subprocess
import uuid


def _read_windows_machine_guid() -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
            val, _ = winreg.QueryValueEx(key, "MachineGuid")
            return str(val).strip()
    except Exception:
        return ""


def _read_bios_uuid() -> str:
    try:
        out = subprocess.check_output(
            ["powershell", "-NoProfile", "-Command", "(Get-CimInstance Win32_ComputerSystemProduct).UUID"],
            stderr=subprocess.DEVNULL,
            timeout=4,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return out.decode("utf-8", errors="ignore").strip()
    except Exception:
        return ""


def get_primary_mac() -> str:
    node = uuid.getnode()
    return ":".join(f"{(node >> ele) & 0xFF:02X}" for ele in range(40, -1, -8))


def get_permanent_machine_id() -> str:
    """
    Generates an unchangeable permanent Hardware ID using Windows MachineGuid + BIOS UUID.
    Survives Wi-Fi/Ethernet switches, VPNs, restarts, and tracker reinstalls.
    """
    guid = _read_windows_machine_guid()
    bios = _read_bios_uuid()
    raw = f"{guid}|{bios}" if (guid or bios) else f"{socket.gethostname()}|{get_primary_mac()}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8].upper()
    return f"PC-{digest}"


def get_machine_profile() -> dict:
    return {
        "machine_id": get_permanent_machine_id(),
        "hostname": socket.gethostname(),
        "os": f"{platform.system()} {platform.release()}",
        "mac_address": get_primary_mac(),
    }
