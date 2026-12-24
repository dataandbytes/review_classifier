"""Write deploy/.env with random database passwords. Never overwrites an existing file."""

import secrets
from pathlib import Path

path = Path(__file__).parent / ".env"
with open(path, "x", encoding="utf-8", newline="\n") as f:
    f.write(f"DB_OWNER_PASSWORD={secrets.token_urlsafe(32)}\nDB_APP_PASSWORD={secrets.token_urlsafe(32)}\n")
print(f"Wrote {path}")
