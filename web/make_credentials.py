#!/usr/bin/env python3
"""Generate web-dashboard credentials outside the repository.

Writes into OP_WEB_SECRETS_DIR (default /workspace/op-run/web-secrets), directory mode 700:
  secret_key       Flask signing key (random)
  password_hash    scrypt hash of the login password (never the password itself)
  login_password   plaintext login password for the owner, file mode 600

Usage:
  python web/make_credentials.py            # create if missing
  python web/make_credentials.py --rotate   # generate a new login password
"""
import argparse
import base64
import hashlib
import os
import secrets

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 1


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode(), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P,
                        maxmem=128 * SCRYPT_N * SCRYPT_R * 2)
    b64 = lambda b: base64.b64encode(b).decode()
    return "scrypt${}${}${}${}${}".format(SCRYPT_N, SCRYPT_R, SCRYPT_P, b64(salt), b64(dk))


def write_private(path: str, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.chmod(path, 0o600)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rotate", action="store_true", help="generate a new login password")
    ap.add_argument("--dir", default=os.environ.get("OP_WEB_SECRETS_DIR", "/workspace/op-run/web-secrets"))
    a = ap.parse_args()
    os.makedirs(a.dir, mode=0o700, exist_ok=True)
    os.chmod(a.dir, 0o700)
    sk = os.path.join(a.dir, "secret_key")
    if not os.path.exists(sk):
        write_private(sk, secrets.token_hex(32))
        print("created", sk)
    ph = os.path.join(a.dir, "password_hash")
    pw = os.path.join(a.dir, "login_password")
    if a.rotate or not os.path.exists(ph):
        password = secrets.token_urlsafe(18)  # 144 bits of entropy
        write_private(ph, hash_password(password) + "\n")
        write_private(pw, password + "\n")
        print("wrote password hash to", ph)
        print("wrote login password to", pw, "(mode 600; not printed)")
    else:
        print("credentials already exist; use --rotate to change the password")


if __name__ == "__main__":
    main()
