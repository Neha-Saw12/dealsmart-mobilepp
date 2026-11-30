"""MFA encryption key rotation. 1) set MFA_ENCRYPTION_KEY_PREVIOUS=<old key>, MFA_ENCRYPTION_KEY=<new key> and restart;
2) run this once (re-encrypts every TOTP secret with the new key); 3) remove MFA_ENCRYPTION_KEY_PREVIOUS.

Usage: python -m scripts.rotate_mfa_key
"""
from app.core.db import SessionLocal
from app.services.mfa import reencrypt_all

if __name__ == "__main__":
    with SessionLocal() as db:
        print(f"re-encrypted {reencrypt_all(db)} secret(s)")
