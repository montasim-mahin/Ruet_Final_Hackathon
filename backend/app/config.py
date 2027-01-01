import os
import re
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent.parent
load_dotenv(BASE_DIR / ".env")


def _required(name: str) -> str:
    """A secret has no default: a forgotten one must stop the start, not open the door."""
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Set {name} in the environment or in .env (see .env.example)")
    return value


CITY_URL: str = os.getenv("CITY_URL", "http://localhost:12027").rstrip("/")
# In a container, "localhost" is the container itself. docker-compose.yml names the address of the computer around it
if os.getenv("LOCALHOST_IS"):
    CITY_URL = re.sub(r"//(localhost|127\.0\.0\.1)(?=[:/]|$)", f"//{os.environ['LOCALHOST_IS']}", CITY_URL)
CITY_KEY: str = _required("CITY_KEY")
GEMINI_API_KEY: str = os.getenv("GEMINI_API_KEY", "")
GEMINI_API_KEYS: list[str] = [
    k.strip() for k in os.getenv("GEMINI_API_KEYS", "").split(",") if k.strip()
] or ([GEMINI_API_KEY] if GEMINI_API_KEY else [])

DB_PATH: str = os.getenv("DB_PATH", str(BASE_DIR / "data" / "golden_hour.db"))
LOG_PATH: str = os.getenv("LOG_PATH", str(BASE_DIR / "data" / "backend.log"))

HOST: str = os.getenv("HOST", "0.0.0.0")
PORT: int = int(os.getenv("PORT", "9000"))

GEMINI_FAST_MODEL: str = os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite")
GEMINI_VISION_MODEL: str = os.getenv("GEMINI_VISION_MODEL", "gemini-3.5-flash-lite")
GEMINI_BACKUP_MODEL: str = os.getenv("GEMINI_BACKUP_MODEL", "gemini-3.5-flash")  # asked when the first one stays busy

# The first portal accounts. Changing a password here changes it at the next start
ADMIN_USERNAME: str = os.getenv("ADMIN_USERNAME", "admin")
ADMIN_PASSWORD: str = _required("ADMIN_PASSWORD")
BCB_USERNAME: str = os.getenv("BCB_USERNAME", "bcb_officer")
BCB_PASSWORD: str = _required("BCB_PASSWORD")
NEON_USERNAME: str = os.getenv("NEON_USERNAME", "neon_officer")
NEON_PASSWORD: str = _required("NEON_PASSWORD")

JWT_SECRET: str = _required("JWT_SECRET")
