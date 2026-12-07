# Security policy

Field Cache runs on a local network and stores admin passwords, radio encryption keys and a device private key. Please report security problems privately so they can be fixed before they are public.

## Reporting a problem

Use GitHub's **Report a vulnerability** button on this repository's **Security** tab. Include:

- What an attacker could do, and from where (the same Wi-Fi, a USB device, a crafted file).
- Steps to reproduce, and the Field Cache version from **Settings → About**.

Please don't open a public issue or pull request for a security problem until it's fixed. You should hear back within a week.

## Supported versions

Only the latest version on `main` gets security fixes.

## What's in scope

- The web portal, Settings and the radio service APIs.
- Admin sign-in, the certificate authority and HTTPS setup, and the key vault.
- The installer and update scripts.
- Anything that could make a radio transmit without a person asking, or send commands outside a radio service's allowlist.

Out of scope: problems in Kiwix, Meshtastic, the Mayhem firmware, Raspberry Pi OS or other upstream projects. Report those to the project concerned.

## Good to know

- Reading content and maps needs no password, by design. Changes need the admin password.
- Field Cache is designed for a trusted local network or its own hotspot. Don't expose it to the internet.
