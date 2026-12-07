"""Initialize the private Compose env file for a developer installation."""

import os
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from repody_common.entitlements import LicenseClaims, sign_license_token


def initialize() -> None:
    key = Ed25519PrivateKey.generate()
    encoding = serialization.Encoding.PEM
    now = datetime.now(UTC)
    license_token = sign_license_token(
        LicenseClaims(
            customer_id="local-development",
            modules=("idp", "fraud"),
            issued_at=now,
            expires_at=now + timedelta(days=3650),
            support_tier="development",
        ),
        key.private_bytes(
            encoding, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode(),
    )
    public_key = (
        key.public_key()
        .public_bytes(encoding, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    credentials = {
        name: secrets.token_hex(24)
        for name in (
            "POSTGRES_PASSWORD",
            "REPODY_CORE_MIGRATOR_PASSWORD",
            "REPODY_CORE_APP_PASSWORD",
            "HATCHET_DB_PASSWORD",
            "KEYCLOAK_DB_PASSWORD",
            "S3_SECRET_KEY",
            "AUTH_SECRET",
            "AUTH_KEYCLOAK_CLIENT_SECRET",
            "KEYCLOAK_ADMIN_CLIENT_SECRET",
            "KEYCLOAK_BOOTSTRAP_PASSWORD",
        )
    }
    values = {
        **credentials,
        "HATCHET_ADMIN_PASSWORD": "Aa!" + secrets.token_hex(24),
        "REPODY_LICENSE_TOKEN": license_token,
        "REPODY_LICENSE_PUBLIC_KEY_PEM": f"'{public_key.rstrip()}'",
    }
    # The launcher gives this process a private working directory.
    fd = os.open(Path(".env.platform.local"), os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write("# Local Compose credentials. Keep this file private.\n")
        stream.writelines(f"{key}={value}\n" for key, value in values.items())


if __name__ == "__main__":
    initialize()
