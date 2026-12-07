# Contributing to Field Cache

Thanks for helping. Bug reports, hardware test reports, docs fixes and code are all welcome.

## Reporting a problem

Open a GitHub issue with:

- What you did, what you expected, and what happened.
- Your hardware (Pi model, radios and their firmware versions) and the Field Cache version from **Settings → About**.
- Logs from **Settings → System → Export Troubleshooting Logs**, if they help. **Read them first** and remove anything private: network names, addresses, call signs, DMR IDs, locations and node names.

For security problems, don't open a public issue; see [SECURITY.md](SECURITY.md).

## Hardware test reports

Tested a radio or board that isn't in the readme's tested hardware list? Open an issue with the model, firmware version, cable and what worked. Those reports help the most.

## Sending changes

1. Fork the repository and create a branch from `main`.
2. Keep each pull request to one feature or fix.
3. Run the checks before you push:

   ```bash
   python3 -m pip install -r tests/requirements-unit.txt
   bash scripts/check.sh
   ```

   GitHub runs the same checks, plus a browser smoke test, on every pull request.
4. Add or update tests for behavior you change, and update the guide in `docs/` that covers it.
5. Describe what changed and how you tested it. If you tested on real hardware, say which.

## Ground rules

- **No transmitting without a person.** Code must never make a radio transmit on its own. Radio services use allowlists of commands; keep new commands on the allowlist and explain why each is safe. See [Radio use and the law](docs/radio-legal.md).
- **Offline first.** Everything must keep working with no internet. Bundle what the browser needs; don't load fonts, scripts or styles from the web.
- **No secrets or personal data in the repo.** No real passwords, tokens, API keys, call signs, DMR IDs, home locations or private network addresses, in code, tests or docs. Use placeholders like `W7AAA` and `1234567`.
- **Debian packages first.** The installer uses `apt` packages from Debian and Raspberry Pi OS. Avoid adding `pip` or other downloaded dependencies to the device.
- **Plain, American English** in the interface and docs. Keep text readable at a glance by someone under stress.
- **Accessibility.** Keep the contrast rules in the [branding guide](docs/branding.md), label every control, and pair status colors with text.

## License

By contributing, you agree that your contributions are licensed under the project's [MIT License](LICENSE).
