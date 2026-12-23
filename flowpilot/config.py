import os
from pathlib import Path
from cryptography.fernet import Fernet

ROOT = Path(os.getenv("FLOWPILOT_DATA", "./data")).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
ARTIFACTS = ROOT / "artifacts"
ARTIFACTS.mkdir(exist_ok=True)
DB_URL = os.getenv("DATABASE_URL", "").strip()
TOKEN = os.getenv("FLOWPILOT_TOKEN", "")
VIEWER_TOKEN = os.getenv("FLOWPILOT_VIEWER_TOKEN", "")
BROWSER_EXECUTABLE = os.getenv("BROWSER_EXECUTABLE")
ALLOW_PRIVATE = os.getenv("FLOWPILOT_ALLOW_PRIVATE", "false").lower() == "true"
MAX_BYTES = int(os.getenv("FLOWPILOT_MAX_FILE_BYTES", str(50 * 1024 * 1024)))
MAX_RUN_SECONDS = int(os.getenv("FLOWPILOT_MAX_RUN_SECONDS", "3600"))
OTP_TIMEOUT = int(os.getenv("FLOWPILOT_OTP_TIMEOUT", "600"))

def cipher():
    key = os.getenv("FLOWPILOT_ENCRYPTION_KEY")
    if key:
        return Fernet(key.encode())
    if DB_URL:
        raise RuntimeError("Set FLOWPILOT_ENCRYPTION_KEY when using PostgreSQL.")
    path = ROOT / ".key"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(Fernet.generate_key())
    except FileExistsError:
        pass
    # Concurrent local processes may be creating the key.
    import time
    for _ in range(20):
        key = path.read_bytes()
        if key:
            return Fernet(key)
        time.sleep(.05)
    raise RuntimeError("Unable to load encryption key.")

def encrypt(value: str) -> str:
    return cipher().encrypt(value.encode()).decode()

def decrypt(value: str) -> str:
    return cipher().decrypt(value.encode()).decode()
