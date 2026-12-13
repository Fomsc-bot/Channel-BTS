"""
setup_oauth.py — One-time local helper to generate YouTube OAuth2 credentials.

Run this locally (NOT in GitHub Actions) to authorize a YouTube channel,
verify its channel ID, and generate the YOUTUBE_CREDENTIALS_JSON secret.

Prerequisites:
  1. Create a Google Cloud project
  2. Enable YouTube Data API v3
  3. Create an OAuth2 "Desktop app" client (download client_secrets.json)
  4. pip install google-auth-oauthlib google-auth-httplib2

Usage:
    python src/setup_oauth.py --client-secrets path/to/client_secrets.json --expected-channel-id UC...
    python src/setup_oauth.py --client-id YOUR_ID --client-secret YOUR_SECRET --expected-channel-id UC...
"""

import argparse
import base64
import json
import os
import sys
from pathlib import Path

from googleapiclient.discovery import build

try:
    from google_auth_oauthlib.flow import InstalledAppFlow
except ImportError:
    print("ERROR: google-auth-oauthlib not installed. Run: pip install google-auth-oauthlib")
    sys.exit(1)

YOUTUBE_AND_BLOGGER_SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.force-ssl",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
    "https://www.googleapis.com/auth/blogger",
]

BLOGGER_ONLY_SCOPES = [
    "https://www.googleapis.com/auth/blogger",
]

SCOPES = YOUTUBE_AND_BLOGGER_SCOPES


def run_oauth_flow(
    client_secrets_path: str,
    scopes: list[str] | None = None,
    expected_channel_id: str | None = None,
) -> dict:
    """Run the OAuth2 flow and return credentials dict."""
    active_scopes = scopes or SCOPES
    flow = InstalledAppFlow.from_client_secrets_file(client_secrets_path, scopes=active_scopes)
    creds = flow.run_local_server(
        port=0, prompt="select_account consent", access_type="offline"
    )
    if not creds.refresh_token:
        raise RuntimeError(
            "Google did not return a refresh token. Revoke this app's access in "
            "your Google Account and run the authorization again."
        )

    creds_dict = {
        "client_id": creds.client_id,
        "client_secret": creds.client_secret,
        "refresh_token": creds.refresh_token,
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": active_scopes,
    }
    if expected_channel_id:
        verify_youtube_channel(creds, expected_channel_id)
    return creds_dict


def run_oauth_flow_from_id_secret(
    client_id: str,
    client_secret: str,
    scopes: list[str] | None = None,
    expected_channel_id: str | None = None,
) -> dict:
    """Run OAuth2 flow using client_id and client_secret directly."""
    active_scopes = scopes or SCOPES
    # Build a minimal client_secrets.json in memory
    client_config = {
        "installed": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob", "http://localhost"],
        }
    }
    flow = InstalledAppFlow.from_client_config(client_config, scopes=active_scopes)
    creds = flow.run_local_server(
        port=0, prompt="select_account consent", access_type="offline"
    )
    if not creds.refresh_token:
        raise RuntimeError(
            "Google did not return a refresh token. Revoke this app's access in "
            "your Google Account and run the authorization again."
        )

    creds_dict = {
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": creds.refresh_token,
        "token_uri": "https://oauth2.googleapis.com/token",
        "scopes": active_scopes,
    }
    if expected_channel_id:
        verify_youtube_channel(creds, expected_channel_id)
    return creds_dict


def verify_youtube_channel(credentials, expected_channel_id: str) -> dict:
    """Verify that OAuth authorizes the exact YouTube channel requested."""
    youtube = build("youtube", "v3", credentials=credentials, cache_discovery=False)
    response = youtube.channels().list(part="snippet", mine=True).execute()
    channels = response.get("items", [])
    if not channels:
        raise RuntimeError(
            "Google authorization succeeded, but YouTube returned no channel. "
            "Check that the selected Google account manages a YouTube channel."
        )

    print("\nYouTube channel(s) visible to this authorization:")
    for channel in channels:
        title = channel.get("snippet", {}).get("title", "(untitled)")
        print(f"  {title}: {channel.get('id', '(no ID)')}")

    matching_channel = next(
        (channel for channel in channels if channel.get("id") == expected_channel_id),
        None,
    )
    if matching_channel is None:
        raise ValueError(
            f"The authorized account did not return expected channel "
            f"{expected_channel_id!r}; no replacement credentials were generated."
        )
    print(
        "Verified requested channel is visible to this authorization: "
        f"{matching_channel.get('snippet', {}).get('title', '(untitled)')} "
        f"({matching_channel['id']})"
    )
    return matching_channel


def main():
    parser = argparse.ArgumentParser(
        description="Generate YouTube OAuth2 refresh token for GitHub Secrets."
    )
    parser.add_argument(
        "--client-secrets", default=None,
        help="Path to client_secrets.json downloaded from Google Cloud Console"
    )
    parser.add_argument("--client-id", default=None, help="OAuth2 client ID")
    parser.add_argument("--client-secret", default=None, help="OAuth2 client secret")
    parser.add_argument(
        "--expected-channel-id",
        help="YouTube channel ID that must be authorized before credentials are output",
    )
    parser.add_argument(
        "--blogger-only",
        action="store_true",
        help="Request only Google Blogger OAuth scope (for BLOGGER_CREDENTIALS_JSON)",
    )
    args = parser.parse_args()

    selected_scopes = BLOGGER_ONLY_SCOPES if args.blogger_only else YOUTUBE_AND_BLOGGER_SCOPES
    if not args.blogger_only and not args.expected_channel_id:
        parser.error(
            "--expected-channel-id is required for YouTube authorization. "
            "Find it in YouTube Studio > Settings > Channel > Advanced settings."
        )
    if not args.client_secrets and not (args.client_id and args.client_secret):
        parser.error("Provide --client-secrets OR both --client-id and --client-secret.")

    if args.client_secrets:
        if not Path(args.client_secrets).exists():
            print(f"ERROR: File not found: {args.client_secrets}")
            sys.exit(1)
        creds_dict = run_oauth_flow(
            args.client_secrets,
            scopes=selected_scopes,
            expected_channel_id=args.expected_channel_id,
        )
    elif args.client_id and args.client_secret:
        creds_dict = run_oauth_flow_from_id_secret(
            args.client_id,
            args.client_secret,
            scopes=selected_scopes,
            expected_channel_id=args.expected_channel_id,
        )

    # Pretty-print credentials
    print("\n" + "=" * 60)
    print("✅ OAuth2 credentials obtained!")
    print("=" * 60)
    # Base64-encode for GitHub Secret
    encoded = base64.b64encode(json.dumps(creds_dict).encode()).decode()
    secret_name = "BLOGGER_CREDENTIALS_JSON" if args.blogger_only else "YOUTUBE_CREDENTIALS_JSON"
    print("\n" + "=" * 60)
    print(f"📋 {secret_name} (copy this entire value into GitHub Secrets):")
    print("=" * 60)
    print(encoded)
    print("\n" + "=" * 60)
    print("Steps:")
    print("  1. Go to your GitHub repo → Settings → Secrets and variables → Actions")
    print(f"  2. Create or update the {secret_name} secret")
    print("  3. Paste the base64 string above as the value and save the secret")
    print("=" * 60)

    # Also save locally for reference (gitignored)
    local_path = Path(
        "output/blogger_credentials_local.json" if args.blogger_only
        else "output/yt_credentials_local.json"
    )
    local_path.parent.mkdir(exist_ok=True)
    with open(local_path, "w") as f:
        json.dump(creds_dict, f, indent=2)
    print(f"\nLocal copy saved (gitignored): {local_path}")
    print("⚠️  Do NOT commit this file to git!")


if __name__ == "__main__":
    main()
