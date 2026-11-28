# Secure connections

PipBoy-Cache works offline and creates its own certificate authority (CA). The public authority certificate tells your devices which issuer to trust. The server certificate identifies the names and addresses covered by this device's HTTPS connection. Private keys never leave the device; only the public authority certificate is downloaded.

Open Settings > System > Security to view the authority name, SHA-256 fingerprint, expiration dates, and covered names. Set an admin password in Settings before regenerating certificates. Use the secure address before signing in.

## Trust each phone and computer

Open `/trust/` on the device you want to connect. It is available over plain HTTP as well as HTTPS. Before installing anything, compare its fingerprint with Security or a fingerprint supplied by the owner. Download the authority certificate, then:

- **iPhone or iPad:** Settings > Profile Downloaded > Install. Then Settings > General > About > Certificate Trust Settings; enable full trust for the PipBoy-Cache authority.
- **Android:** Settings > Security > Encryption & credentials > Install a certificate > CA certificate. Select the downloaded file. Wording varies by phone.
- **Windows:** Open the file > Install Certificate > Local Machine or Current User. Place it in Trusted Root Certification Authorities.
- **Mac:** Open the certificate in Keychain Access, add it to a keychain, open its Trust settings, and select Always Trust.
- **Firefox:** Firefox keeps its own list. If necessary, use Settings > Privacy & Security > Certificates > View Certificates > Import and allow the authority to identify websites.

Continue to the secure site using the link on the help page. Removing the certificate from device settings (and Firefox if imported there) undoes trust.

## Regeneration

The server certificate renews itself automatically. Regenerate it manually when its covered names need updating or to replace that certificate. Devices that already trust the authority keep working. Confirm the action and reload the page if the connection changes.

Regenerate the certificate authority to cut off every device at once, for example after suspected private key exposure. Type REGENERATE in the danger area. Every phone and computer will show warnings until its owner installs the new authority certificate. Compare the new fingerprint before trusting it. Previously downloaded certificates will no longer establish trust in the new server certificate.
