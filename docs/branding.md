# PipBoy-Cache branding and appearance

Use **PipBoy-Cache** as the product name. Header artwork lives at `images/pipboy-cache-<theme-id>.svg`. All five SVG files share a 1200×400 viewBox; preserve those proportions and keep headers compact. Charcoal / Blue retains its artwork edge fade. The three new dark appearances display crisp artwork without a mask.

| Appearance | Background | Cards | Main text | Secondary text | Accent |
| --- | --- | --- | --- | --- | --- |
| Terminal / Green (default) | `#070e09` | `#112018` | `#82ef91` | `#b0d9b7` | `#64f578` |
| Terminal / Amber | `#100c06` | `#241b0e` | `#ffd080` | `#dec59d` | `#ffc15c` |
| Field / Olive | `#191d14` | `#2d3423` | `#eee5c7` | `#d0c7a7` | `#d9ac75` |
| Charcoal / Blue | `#151B21` | `#212A33` | `#F4F8FA` | `#B7C7D2` | `#38B6FF` |
| Light | `#F3F7F6` | `#FFFFFF` | `#172B2D` | `#496163` | `#006E68` |

Theme IDs are `terminal-green`, `terminal-amber`, `field-olive`, `charcoal-blue`, and `light`, respectively. Terminal appearances use system monospace fonts, square corners, uppercase headings with a restrained glow, and faint static CSS scanlines. Reduced-motion preferences remove the scanlines. Field / Olive uses sturdy 2px borders, small corners, and uppercase headings without glow or scanlines. All fonts and artwork work offline; no downloads are required.

Choose an appearance at the top right of **Settings**. PipBoy-Cache remembers the choice in the current browser and applies it to Home, Settings, Maps, the library placeholder, and the progress panel. The internal storage key remains `preppercache-theme`. The map basemap has its own setting under **Settings → Maps**.

Shared tokens and component styles live in [theme.css](../web/theme.css). Page styles consume these tokens with Light fallback values. Use the theme accent for links, focus, selection, and progress. Primary buttons use contrasting text. Keep green, amber, and red distinguishable for success, warning, and error, and pair status colors with readable labels. Terminal / Green uses a brighter blue-green success color to distinguish it from normal text. Category icons retain their own colors, including red for First Aid. Use the shared house icon for Home buttons.

Check normal text against its actual background for at least 4.5:1 contrast, including muted text on cards and button text in both normal and hover states. Accents against the page background, focus borders against cards, and error indicators against cards must reach at least 3:1. Keep glow confined to headings and scanlines faint enough to preserve readable body text.

The Kiwix library index, reader toolbar, and search results follow the selected appearance through `web/kiwix-skin/pipboy-kiwix.css`, injected by nginx. Book content and the Light appearance keep their original look.

The map's contour lines and MGRS grid take their color from the selected appearance's accent. Contrast is tuned to the map style chosen in Map Settings, not the page appearance: on dark map styles the accent is used as is and tints the hillshade highlights; on light map styles the accent is darkened, labels are dark with a white halo, and hillshade uses neutral shadows so roads and place labels stay readable. River direction arrows use dark water blue and obstacle symbols use dark red on light map styles; on dark map styles they use light blue and light warm colors, respectively. Both use contrasting halos, and obstacle labels use the existing map label and halo colors. Trail lines use dark red-brown and tracks use dark gray-brown on light map styles; on dark map styles they use light orange and light tan. Power line overlays use dark violet on light map styles and light violet on dark map styles, with contrasting halos. Flood zone shading uses dark blue for floodways, blue for high risk, and orange for moderate risk on light map styles; dark map styles use lighter blue and orange shades for contrast.
