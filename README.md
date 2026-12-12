# Breath band v4: box with strap slots + separate straps

## Files
| File | Print |
|---|---|
| `box_TPU.stl` | The housing, with a **strap slot on each long side** |
| `straps_TPU_A_and_B.stl` | Two TPU straps, side by side (optional if you use velcro) |
| `lid.stl`, `mid_plate.stl` | As before |
| `.step` files | Open/edit in Fusion 360 or FreeCAD |
| `band_cad.py` | Source: `STRAP_MODE = "slots"` (this version) or `"integrated"` (one-piece band) |

Box: 75 x 50 mm footprint (with slots), 32.5 mm tall with lid. Straps: 56 x 150 mm plate area.

## Strap option 1: velcro (fastest)
Use a **25 mm velcro strap**. Thread it up through one slot, over the lid, down through the other slot, then around your arm and stick it. Running it over the lid also holds the lid shut.

## Strap option 2: printed TPU straps
1. **Strap A** (peg at the far end) goes on one side, **strap B** (size holes) on the other.
2. Anchor each strap: push its square end through the slot, wrap it round the bar, fold it back and push the **anchor peg** (about 29 mm from the end) through one of the two anchor holes.
3. Close it like a watch: B goes over A, and A's peg goes through one of B's holes. This fits an arm of about 145-225 mm.

## Print settings (TPU)
- **Dry the TPU first.** Wet TPU bubbles, strings and jams.
- Generic TPU profile, max volumetric speed **2.5 mm³/s**, external spool (not the AMS)
- 0.28 mm layers for speed, **3 walls**, 15% gyroid infill, no supports
- Print the box **on its own**, then the straps in a second print
