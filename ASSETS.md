# Dungeon viewer artwork

The viewer uses one small CC0 pixel-art pack plus original utility icons. Artwork changes presentation only: the dungeon map stays primary, and every action, outcome, resource, and hidden-information rule remains owned by the existing game.

## Downloaded artwork

| File | Source and license | Use |
|---|---|---|
| `tara_dungeon/game/public/assets/tiny-dungeon.png` | Kenney, Tiny Dungeon 1.0; CC0 1.0 | Unmodified 192 × 176 atlas of 132 sprites, each 16 × 16 pixels |
| `tara_dungeon/game/public/assets/stone.png` | Tile 0040 from the same pack; CC0 1.0 | Unmodified 16 × 16 stone texture for discovered room tiles |
| `tara_dungeon/game/public/assets/KENNEY-LICENSE.txt` | Original license supplied with the archive | Preserved license and creator information |

Canonical source: [Kenney Tiny Dungeon](https://kenney.nl/assets/tiny-dungeon).
The site identifies the pack as CC0. The primary download returned HTTP 403 during
this work, so the archive was downloaded from the author's
[OpenGameArt distribution](https://opengameart.org/content/tiny-dungeon), using
[its ZIP archive](https://opengameart.org/sites/default/files/kenney_tinydungeon.zip).
The included license also identifies Kenney and permits personal, educational,
and commercial use. Attribution is optional; credit is retained here voluntarily.

Unmodified atlas SHA256:
`d24e60a41e4ac7a745c0304dfde121143688557f40215f23221c29cfe683825f`.

Other sources reviewed: Kenney's 1-Bit Pack, itch.io's dungeon asset listings,
and Game-icons.net. No files from those sources are included. Game-icons.net's
CC BY credit requirements differ from this pack's CC0 license; a general listing
was not treated as evidence that every asset is free to redistribute.

## Visual mapping

Atlas indices count left to right across 12 columns, starting at zero. Public
names and item kinds select artwork; no internal room, potion, or RNG state is read.

| Existing content | Atlas index |
|---|---|
| Warrior / Guardian | 96 / 97 |
| Thief / Mage / Ranger | 111 / 84 / 112 |
| Battlemage / Acrobat | 87 / 99 |
| Goblin scout / Crypt guard | 123 / 97 |
| Ash spider / Bone archer | 122 / 124 |
| The Warden | 110; stock creature portrait |
| Sword / axe / hammer / shield | 104 / 118 / 117 / 102 |
| Potions | 113–116; public color only |
| Chest / reward action | 89–90 |

Potion colors do not indicate beneficial or harmful effects. Unknown effects
remain unknown. Violet and amber display colors use CSS hue adjustment on a
stock bottle; the original downloaded images are unchanged. Identified potions
use a generic bottle rather than inventing new item properties.

## Original graphics and runtime delivery

`tara_dungeon/game/public/assets/utility-icons.svg` is original project artwork,
not imported third-party content. Repository terms apply; no separate third-party
license applies. It contains nine 16 × 16 vector pixel icons in a 144 × 16 sheet:
key, scroll, rope, lockpick, bow, magic, bag, retreat, and body armor.
The CSS room architecture, lighting, fog, and frames are also original project work.

The small atlas, stone tile, and utility SVG are embedded as CSS data URLs in
`game.css`. This avoids new backend asset routes, external image requests, or a
server restart. The original files remain in `public/assets/` for provenance and
reuse. There is no frontend build requirement or image-generation dependency.
Sprite crops use CSS coordinates and nearest-neighbor scaling; labels remain
readable when decorative images are unavailable.

To extend the art, select a tile in the existing atlas and use `sprite(index)`
from `dom.js`, or select an original utility symbol with `pixelIcon(kind)`.
Keep mappings in the relevant presentation module. When replacing an embedded
sheet, update its source file and CSS data URL together, check the 12-column or
9-column layout, and run `mise run test-browser`. Document the new source and
license before using a different pack.

## Missing artwork and optional generation briefs

These are visual follow-ups, not new mechanics or content requirements.

| Artwork | Current fallback | Desired output and prompt |
|---|---|---|
| Unique Warden | Stock red creature, tile 110 | Transparent PNG, 16 × 16 logical pixels, displayed at 64 × 64. "Front-facing dungeon warden in worn iron armor, large readable silhouette, muted charcoal, rust and gold palette, crisp pixel edges matching the Tiny Dungeon scale, no text or interface." |
| Skeletal archer | Hooded skull, tile 124 | Transparent PNG, 16 × 16, displayed at 64 × 64. "Readable skeleton holding a short bow, restrained gray-brown fantasy palette, crisp pixel art, no text, no background." |
| Distinctive room header | Reusable original CSS arches | Landscape 320 × 112 PNG/WebP. "Small atmospheric pixel-art dungeon ruin banner, torchlit stone, restrained gray, amber and teal palette, readable dark space for a room title, no characters, no text or UI." |

Keep room headers secondary to the playable map. Do not generate large hero
illustrations or add artwork that reveals undiscovered enemies, traps, or rewards.
