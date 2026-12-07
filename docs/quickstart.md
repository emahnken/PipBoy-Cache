# Field Cache quick start

Field Cache turns a Raspberry Pi 4 into an offline library and map server. Phones, tablets, and laptops connect to it over Wi-Fi and use it in a web browser, with no internet needed after setup.

This guide gets a new unit running. The [readme](../readme.md) has the full install notes, and each radio or accessory has its own guide.

## What you need

- A Raspberry Pi 4 with a good USB-C power supply (the official 5.1 V 3 A supply is a safe choice).
- A microSD card of **128 GB or more**. Use **256 GB or more** for the larger Wikipedia editions or many maps.
- Ethernet for the first install. The install downloads system packages and your library.
- A computer on the same network, for SSH.

Radios and other accessories are optional. Add them after the base system works.

## 1. Write the card

1. Open [Raspberry Pi Imager](https://www.raspberrypi.com/software/).
2. Choose **Raspberry Pi 4** and **Raspberry Pi OS Lite (64-bit)**.
3. Choose the microSD card. **Writing erases everything on it.**
4. In the customization settings, set a username and strong password, the hostname `preppercache`, and **Enable SSH**. Add your Wi-Fi only if you can't use Ethernet.
5. Write the card, put it in the Pi, connect Ethernet, and power on.

## 2. Install Field Cache

Wait a few minutes for the first boot, then connect from your computer:

```bash
ssh <your-username>@preppercache.local
```

If that name doesn't resolve, find the Pi's address in your router's device list and use it instead.

Update the system, then reboot:

```bash
sudo apt update
sudo apt full-upgrade -y
sudo apt install -y git
sudo reboot
```

Reconnect with SSH, then install:

```bash
git clone https://github.com/emahnken/PipBoy-Cache.git PipBoy-Cache
cd PipBoy-Cache
sudo ./scripts/install_preppercache.sh
```

## 3. Finish setup in the browser

1. Open `http://preppercache.local/` (or the Pi's address).
2. Choose a library size, then select **Complete Setup**. The download can take hours on a slow connection. Keep the Pi powered and connected. If a download stops, Field Cache picks it up again on its own.
3. Open **Settings → System → Admin Access** and set an admin password. Reading content and maps never needs it, but changes to power, storage, Wi-Fi, files, and radios do.
4. Open **Settings → Maps** to download maps for your country or U.S. region.

## 4. Trust the secure connection

Field Cache makes its own certificate authority, so it can use HTTPS with no internet. Browsers warn about it until you trust it on each phone or computer:

1. Open `/trust/` on the device, for example `http://preppercache.local/trust/`.
2. Compare the fingerprint shown there with **Settings → System → Security**.
3. Install the certificate as the page describes for your device.

Then use the `https://` address for signing in. See the [security guide](security.md) for step-by-step device instructions.

## 5. Turn on the hotspot (for use away from home)

In **Settings → Wi-Fi**, choose a network name and a passphrase of 12 to 63 characters, then select **Apply Config**. The hotspot has no default passphrase and stays off until you set one. The network name defaults to `PipBoy-Cache`.

Once a device joins the hotspot, open `http://10.10.10.10`.

## Using it in the field

1. Power the Pi from a USB power bank or adapter and wait about a minute.
2. Join the Field Cache Wi-Fi from a phone, tablet, or laptop.
3. Open `http://10.10.10.10` and browse.

The home page has cards for the full library, maps, Medical & First Aid, Food and Water, Survival & Shelter, Repair, Communication, and Power and Energy. Settings is the last card.

To shut down safely, use **Settings → System**, or add a [shutdown button](gpio.md).

## Optional hardware

| Hardware | What Field Cache does with it | Guide |
| --- | --- | --- |
| Meshtastic radio (tested: M5Stack Cardputer ADV with Cap LoRa-1262) | Mesh map, message log, and a compose box | [Mesh](mesh.md) |
| HackRF One + PortaPack H4M (Mayhem firmware) | Status, SD card copies, clock and GPS sync, frequency lists, aircraft on the map. Receive only | [Sigint](sigint.md) |
| Baofeng UV-82 | Read, back up, and write channels | [Handheld](handheld.md) |
| Baofeng DM-32UV | Read the codeplug, write analog channels and zones | [DM-32UV](dm32.md) |
| Repeater lists | Import your own lists and free sources, show them on the map | [Repeaters](repeaters.md) |
| Shutdown button, 0.91-inch OLED | Safe shutdown and a status display | [GPIO](gpio.md) |

Before programming any radio, read [Radio use and the law](radio-legal.md).

## If something goes wrong

- **A download failed:** **Settings → Content** names the file. Use **Resume Content Download**.
- **A ZIM won't load:** open **Details** on the error to see the Content Log.
- **You forgot the admin password:** with SSH, delete `admin-password.json` from `/srv/preppercache/data` and run `sudo systemctl restart preppercache-portal`. Then set a new password.
- **Anything else:** **Settings → System → Export Troubleshooting Logs** downloads recent logs. Check them for anything private before sharing.
