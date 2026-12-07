# Radio use and the law

Field Cache can program radios, send mesh messages and receive many kinds of signals. Radio rules are set by each country, and you are responsible for following them where you use it. This page covers the common U.S. (FCC) rules. It is a guide, not legal advice; check the current rules for your country before you transmit.

## What Field Cache transmits, and what it never does

| Feature | Transmits? |
| --- | --- |
| Library, maps, hotspot | Only ordinary Wi-Fi, like any home router |
| Mesh radio (Meshtastic) | **Yes, when you send a message** from the compose box, and as part of the radio's normal Meshtastic traffic. The Check radio button talks only to the attached radio and is never sent over the air |
| PortaPack H4M | **Never.** Field Cache sends only commands from a fixed receive-only list and refuses anything that could start the transmitter, change firmware or write device memory |
| Baofeng UV-82 and DM-32UV | **Never.** Reading and writing channels happens over the programming cable. The radio only transmits when someone presses its PTT button |

Writing a channel into a radio is not transmitting. Using that channel to transmit is, and that is where licenses apply.

## Handheld radios (Baofeng UV-82 and DM-32UV)

- **Amateur (ham) bands** (in the U.S., 144-148 MHz and 420-450 MHz on these radios) need an amateur radio license, Technician or higher. Identify with your call sign as the rules require.
- **FRS and GMRS** (462 and 467 MHz) need a radio certified for those services under FCC Part 95. The UV-82 and DM-32UV are not certified for them, so don't transmit there with these radios, even with a GMRS license.
- **MURS, marine VHF and NOAA weather** need certified radios too. NOAA Weather Radio is listen only.
- **Business, public safety and government frequencies** need a license for that frequency and a radio certified for it.
- **Receiving** on any of these frequencies is allowed with these radios.

The [handheld guide](handheld.md#phase-5c-rules-check) describes the built-in rules check. It looks at every channel that can transmit, names the rule it may break, and can make any of them receive only. Choose your license in the rules check on **Settings → Comms → Handheld** so it knows what you're allowed to use.

In an emergency where life or property is in immediate danger and no other means of communication is available, FCC rules allow any station to transmit for help (47 CFR 97.403 for amateur stations). Don't count on that as a plan; get licensed and practice.

## Encryption

In the United States, amateur radio transmissions may not be encrypted to hide their meaning. Don't use the key vault's encryption keys on amateur frequencies. Encrypted voice is only for frequencies licensed for it, such as some business or public safety licenses. See [the key vault](security.md#key-vault).

## Mesh radios (Meshtastic)

- In the U.S., Meshtastic's `US` region uses the 902-928 MHz band, which needs no license for ordinary use with a certified radio.
- Set the radio's region for the country you're in. Using another country's region can put you on frequencies you aren't allowed to use. Field Cache never changes the radio's region.
- Meshtastic's licensed (ham) mode turns off encryption so the radio can follow amateur rules. Use it only with an amateur license, and set your call sign as the node name.

## Receiving (PortaPack, ADS-B and scanning)

- Receiving aircraft ADS-B, weather broadcasts, amateur, public safety and other unencrypted signals is generally legal in the U.S.
- U.S. federal law prohibits intercepting cellular phone calls and some other private communications, and sharing or using the contents of private communications you happen to hear. Don't record, share or act on them.
- Some states and cities restrict scanners in vehicles or while committing a crime. Check local rules if you carry the unit in a vehicle.

## Outside the United States

Bands, license classes and power limits differ by country. The rules check in the handheld guide covers U.S. rules only. Look up your national regulator's rules before transmitting.
