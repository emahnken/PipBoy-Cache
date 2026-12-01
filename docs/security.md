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

## Key vault

The key vault protects radio encryption keys and the device's private key at rest on the SD card. Its controls are in Settings > Comms: the vault, device key pair, activity log, and Destroy key vault are under Settings > Comms > Security, and radio keys are under Settings > Comms > Radio. The Security page links to both. Set an admin password, sign in over HTTPS, and create the vault using that password. Unlocking follows the admin password; lock the vault when finished. If a password change leaves the vault unable to open, use Recover vault with the recovery code and the current admin password.

The recovery code is shown once after creation. Write it down somewhere safe before checking the acknowledgment and pressing Done. Recovery replaces it with a new code, also shown once; replace your saved copy. Losing both the password that opens the vault and its recovery code means losing access to the stored keys.

To generate a radio key, unlock the vault, enter a label and slot number, select AES-256, and press Generate key. The suggested slot is the lowest unused position. Optional notes help identify its purpose. Existing keys can also be imported. Reveal displays a key for 60 seconds; Hide, locking, or hiding the page clears that display. Copy places the ungrouped key on your clipboard; clear the clipboard when finished.

For the Baofeng DM-32, enter all 64 hexadecimal characters in the programming software under **Digital Encrypt**, using type **AES-256**. Put the key in the same position in the key list on every radio: that position is the vault slot number. AES-128 keys have 32 characters and need a compatible radio setting. In the United States, encrypted voice is not allowed on amateur radio frequencies; use only licensed business or public safety frequencies.

The vault cannot erase a key from a radio. A lost radio means generating a new key and reprogramming the others. Deleting a key or destroying the vault only removes the device's stored copy. Destroying the vault also erases its device key pair and cannot be undone.

The device key pair proves that files and key bundles came from this device; later, it can lock keys to individual phones. Its private key never leaves the device. Download public key exports only the public half. Compare the SHA-256 fingerprint to identify that public key. Regenerating the pair changes its fingerprint.

The activity log shows recent vault actions, including unlock failures, key generation, imports, reveals, deletions, and device key regeneration, newest first. Each entry includes local time, a description, detail, and the remote address. It does not display secret key material or passwords.
