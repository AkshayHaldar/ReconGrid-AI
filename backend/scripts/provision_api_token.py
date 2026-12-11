"""Generate a bearer token and print its configuration digest."""

import argparse
import json

from app.core.credential_provisioning import generate_api_token, token_digest


def main() -> None:
    parser = argparse.ArgumentParser(description="Provision a ReconGrid-AI API bearer credential.")
    parser.add_argument("--user-id", required=True, help="Stable operator or service user ID")
    parser.add_argument(
        "--role",
        required=True,
        choices=("ADMIN", "CA_REVIEWER", "READ_ONLY_AUDITOR"),
    )
    args = parser.parse_args()

    plaintext_token = generate_api_token()
    credential = {
        "token_sha256": token_digest(plaintext_token),
        "user_id": args.user_id,
        "role": args.role,
    }

    print("COPY THE PLAINTEXT TOKEN SECURELY NOW; IT WILL NOT BE RECOVERABLE FROM THE STORED DIGEST.")
    print(f"PLAINTEXT_TOKEN={plaintext_token}")
    print("Configure this digest entry only in the server's secret configuration:")
    print(json.dumps(credential, ensure_ascii=False))


if __name__ == "__main__":
    main()
