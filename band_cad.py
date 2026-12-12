"""
band_cad.py - parametric TPU breathing band (ESP32-S3 + MAX30102 + MPU6050 + coin motor + LiPo)
v2: ESP32-S3 KEEPS its pin headers, sensor wires plug on with Dupont (female jumper) plugs.

    pip install cadquery
    python band_cad.py            # writes STEP + STL files into ./out

Change any dimension in the PARAMETERS section, re-run, re-import.
All units mm. Measure YOUR modules with calipers and update the COMPONENT sizes first.

Coordinates: X = long axis of the housing, Y = across (straps go +Y / -Y), Z = up, Z = 0 = skin / bed.

Inside the housing:
  * ESP32-S3 sits at the top on 4 corner brackets, headers pointing DOWN.
    The Dupont plugs hang down in two side channels along the long walls,
    with a WIRE_BEND gap under them so the wires can turn and run to the sensors.
  * Between the two header rows (a ~19 mm wide column) the rest is stacked:
      floor     : MAX30102 (chip down through a window to the skin), MPU6050, coin motor
      mid plate : rests on 4 posts
      on plate  : narrow LiPo + TP4056 charger; slide switch stands against the -X end wall
  * lid: press-fit, lips on the long sides
"""
from pathlib import Path
import cadquery as cq

# ============================ PARAMETERS ============================
# ---- ESP32-S3 board + headers (measure yours!) ------------------------
BOARD_L, BOARD_W, BOARD_T = 70.0, 26.0, 1.6     # ESP32-S3 DevKit PCB
BOARD_TOP_H = 3.4                               # tallest part on top (USB-C / module / pin stubs)
USB_PORTS_Y = (-6.5, 6.5)                       # Y centre of each USB-C port on the board end (measure!)
USB_C_W, USB_C_H = 9.0, 3.2                     # USB-C receptacle size
USB_C_OVERHANG = 0.6                            # how far the receptacle sticks out past the PCB edge
USB_PLUG_W, USB_PLUG_H = 13.0, 7.5              # opening for the cable plug body (overmold)
HEADER_ROW_SPACING = 22.86                      # centre-to-centre distance of the two header rows
HEADER_LEN = 56.0                               # length of one header row (22 pins x 2.54)
HEADER_X = 0.0                                  # header rows centre offset along X (if not centred)
HEADER_SPACER = 2.5                             # black plastic strip under the PCB
DUPONT_LEN = 14.0                               # female Dupont plug housing length
DUPONT_W = 2.6
WIRE_BEND = 5.0                                 # free space under the plugs for the wires to bend

# ---- other parts ---------------------------------------------------------
BATT_L, BATT_W, BATT_T = 35.0, 17.0, 8.0        # 801735 LiPo (~400-450 mAh). Max width ~18 mm!
TP_L, TP_W, TP_T = 26.0, 17.0, 4.8              # TP4056 USB-C module (PCB + connector)
MAX_L, MAX_W, MAX_T = 20.5, 15.5, 4.0           # MAX30102/1 module incl. chip
MAX_WIN_L, MAX_WIN_W = 9.0, 6.0                 # window for the sensor chip (LEDs + photodiode)
MAX_WIN_OFFSET_X = 0.0                          # if the chip is not centred on your module
MPU_L, MPU_W, MPU_T = 21.2, 16.4, 3.2           # GY-521 MPU6050
MOTOR_D, MOTOR_T = 10.0, 3.0                    # coin vibration motor
SW_L, SW_W, SW_H = 8.6, 3.6, 3.6                # SS12D00 slide switch body (stands upright)

# ---- housing ---------------------------------------------------------
CLR = 0.5               # clearance around parts
WIRE_SIDE = 2.5         # extra room beside the board edges for wires (each side)
WALL = 2.0              # side wall thickness
FLOOR_T = 1.2           # floor under the sensors (chip pokes through the window)
CORNER_R = 6.0          # outer corner radius
L1_H = 4.4              # sensor layer height
PLATE_T = 1.0           # mid plate
BRACKET_D = 4.0         # board corner brackets: how far they reach in from the end walls
LID_T = 1.6
LID_LIP_H = 3.0
LID_LIP_T = 1.2
LID_FIT = 0.05          # TPU press-fit clearance (0 = tight, 0.15 = loose)

# ---- strap mode --------------------------------------------------------
STRAP_MODE = "slots"    # "slots": box with a strap slot on each long side (velcro OR separate TPU straps)
                        # "integrated": straps printed in one piece with the box
LUG_SLOT_W = 26.5       # slot length: fits 25 mm velcro / the 24 mm TPU straps
LUG_GAP = 4.0           # slot width (wall to bar)
LUG_BAR_T, LUG_H = 3.0, 6.0     # bar cross-section (Y x Z)
SEP_STRAP_W, SEP_STRAP_T = 24.0, 2.0                 # separate TPU straps
SEP_A_LEN, SEP_B_LEN = 100.0, 150.0
ANCHOR_HOLES = (5.0, 11.0)      # holes at the anchor end (two, for fit tolerance)
ANCHOR_LOOP = 24.0              # strap length that wraps around the bar (hole -> anchor peg)

# ---- straps (integrated mode) -----------------------------------------
STRAP_W = 28.0          # strap width (along X)
STRAP_T = 2.4
STRAP_A_LEN = 85.0      # +Y side, carries the peg
STRAP_B_LEN = 125.0     # -Y side, carries the holes
PEG_AT = 75.0           # peg distance from the housing edge (strap A)
PEG_D, PEG_HEAD_D, PEG_HEAD_T = 3.8, 5.4, 1.2
HOLE_D = 4.2
HOLES_FROM, HOLES_TO, HOLE_STEP = 45.0, 115.0, 6.5   # along strap B from the housing edge
ROOT_LEN, ROOT_H = 7.0, 6.0                          # strengthening ramp where strap meets body
# =====================================================================

OUT = Path(__file__).with_name("out")

# derived sizes
IN_L = BOARD_L + 2 * CLR                                   # 71
IN_W = BOARD_W + 2 * CLR + 2 * WIRE_SIDE                   # 32
OUT_L = IN_L + 2 * WALL
OUT_W = IN_W + 2 * WALL
HEADER_Y = HEADER_ROW_SPACING / 2
COLUMN_W = 2 * (HEADER_Y - DUPONT_W / 2 - CLR)              # free width between the plug rows (~19)
Z_L1_TOP = FLOOR_T + L1_H
Z_PLATE_TOP = Z_L1_TOP + PLATE_T
# PCB bottom: high enough for spacer + plug + wire bend, and above the power stack
Z_BOARD = max(FLOOR_T + WIRE_BEND + HEADER_SPACER + DUPONT_LEN,
              Z_PLATE_TOP + max(BATT_T, TP_T) + 2.0)
Z_DUPONT_BOTTOM = Z_BOARD - HEADER_SPACER - DUPONT_LEN
Z_USB = Z_BOARD + BOARD_T + USB_C_H / 2                    # USB-C centre height
# top rim: above the board parts AND at least 1.2 mm of wall above the USB plug opening
BODY_H = max(Z_BOARD + BOARD_T + BOARD_TOP_H + 0.4, Z_USB + USB_PLUG_H / 2 + 1.2)

# component positions (X centre)
X_MOTOR = -IN_L / 2 + CLR + MOTOR_D / 2 + 3.0              # -27
X_MAX = -4.0
X_MPU = X_MAX + MAX_L / 2 + 1.5 + MPU_L / 2 + 1.5          # just right of the MAX30102
POST = 2.4
X_POST = IN_L / 2 - 0.4 - POST / 2                          # mid-plate posts near the end walls
Y_POST = COLUMN_W / 2 - POST / 2 - 0.2
X_TP = -IN_L / 2 + CLR + TP_L / 2                          # charger against the -X wall (USB-C must reach the opening)
X_BATT = X_TP + TP_L / 2 + 1.0 + BATT_L / 2
X_SW = -IN_L / 2 + 0.3 + SW_W / 2                           # switch upright against the -X end wall
Y_SW = HEADER_Y + 0.5                                       # side channel, -X end (past the header rows)
Z_SW = FLOOR_T                                              # stands on the floor in the corner channel

if BATT_W > COLUMN_W:
    print(f"WARNING: battery {BATT_W} mm wide does not fit between the header rows ({COLUMN_W:.1f} mm).")
if X_BATT + BATT_L / 2 > IN_L / 2 - 0.5:
    print("WARNING: battery + charger are too long for the housing.")


def rbox(l, w, h, r):
    """box with rounded vertical edges, base at z=0, centred in XY"""
    return cq.Workplane("XY").rect(l, w).extrude(h).edges("|Z").fillet(r)


def box(l, w, h, x=0, y=0, z=0):
    return cq.Workplane("XY").box(l, w, h, centered=(True, True, False)).translate((x, y, z))


def strap(length, direction):
    """flat strap leaving the body bottom edge in +Y (direction=1) or -Y (-1), rounded end"""
    y0 = OUT_W / 2 - 1.0      # overlap 1 mm into the wall
    prof = (cq.Workplane("YZ")
            .polyline([(y0, 0), (y0, ROOT_H), (OUT_W / 2 + ROOT_LEN, STRAP_T),
                       (OUT_W / 2 + length - STRAP_W / 2, STRAP_T),
                       (OUT_W / 2 + length - STRAP_W / 2, 0)]).close()
            .extrude(STRAP_W / 2, both=True))
    end = (cq.Workplane("XY").center(0, OUT_W / 2 + length - STRAP_W / 2)
           .circle(STRAP_W / 2).extrude(STRAP_T))
    s = prof.union(end)
    if direction < 0:
        s = s.mirror("XZ")
    return s


def lugs():
    """a strap slot on each long side, at the bottom: a bar held by two posts"""
    out = None
    y0 = OUT_W / 2 - 1.0                    # overlap into the wall
    y_bar = OUT_W / 2 + LUG_GAP
    for sy in (1, -1):
        bar = box(LUG_SLOT_W + 2 * 3.0, LUG_BAR_T, LUG_H, 0, sy * (y_bar + LUG_BAR_T / 2), 0)
        posts = [box(3.0, y_bar + LUG_BAR_T - y0, LUG_H, sx * (LUG_SLOT_W / 2 + 1.5),
                     sy * (y0 + (y_bar + LUG_BAR_T - y0) / 2), 0) for sx in (1, -1)]
        lug = bar.union(posts[0]).union(posts[1])
        out = lug if out is None else out.union(lug)
    return out.edges("|Z").fillet(0.8)


def peg_at(x, y, z_base):
    """mushroom peg pointing +Z from a surface at z_base"""
    stem = cq.Workplane("XY").center(x, y).circle(PEG_D / 2).extrude(SEP_STRAP_T + 0.4).translate((0, 0, z_base - 0.1))
    cone = (cq.Workplane("XY").center(x, y).circle(PEG_D / 2).workplane(offset=0.6)
            .circle(PEG_HEAD_D / 2).loft().translate((0, 0, z_base + SEP_STRAP_T - 0.3)))
    head = (cq.Workplane("XY").center(x, y).circle(PEG_HEAD_D / 2).extrude(PEG_HEAD_T)
            .translate((0, 0, z_base + SEP_STRAP_T + 0.3)).faces(">Z").edges().chamfer(0.5))
    return stem.union(cone).union(head)


def make_sep_strap(length, kind):
    """separate TPU strap, lies along +Y from y=0. Anchor end at y=0 loops round the box's bar:
    thread it through the slot, fold back, push the anchor peg through one of the anchor holes.
    kind 'A' carries the closing peg at the far end, kind 'B' carries the size holes."""
    w, t = SEP_STRAP_W, SEP_STRAP_T
    st = (box(w, length - w / 2, t, 0, (length - w / 2) / 2, 0)
          .union(cq.Workplane("XY").center(0, length - w / 2).circle(w / 2).extrude(t)))
    for yh in ANCHOR_HOLES:
        st = st.cut(cq.Workplane("XY").center(0, yh).circle(HOLE_D / 2).extrude(t + 2).translate((0, 0, -1)))
    st = st.union(peg_at(0, ANCHOR_HOLES[0] + ANCHOR_LOOP, t))
    if kind == "A":
        st = st.union(peg_at(0, length - 8.0, t))
    else:
        y = 60.0
        while y <= length - 8.0:
            st = st.cut(cq.Workplane("XY").center(0, y).circle(HOLE_D / 2).extrude(t + 2).translate((0, 0, -1)))
            y += HOLE_STEP
    return st


def make_body():
    body = rbox(OUT_L, OUT_W, BODY_H, CORNER_R)
    body = body.faces(">Z").edges().fillet(1.2)

    if STRAP_MODE == "integrated":
        body = body.union(strap(STRAP_A_LEN, +1)).union(strap(STRAP_B_LEN, -1))
    else:
        body = body.union(lugs())

    # one open cavity from the floor up
    body = body.cut(rbox(IN_L, IN_W, BODY_H, 3.5).translate((0, 0, FLOOR_T)))

    # 4 posts that carry the mid plate (between the header rows, near the end walls)
    for sx in (1, -1):
        for sy in (1, -1):
            body = body.union(box(POST, POST, L1_H, sx * X_POST, sy * Y_POST, FLOOR_T))
            # tie each post to the end wall so it doesn't wobble in TPU
            body = body.union(box(IN_L / 2 - X_POST + 0.5, 1.2, L1_H, sx * (X_POST + (IN_L / 2 - X_POST) / 2),
                                  sy * Y_POST, FLOOR_T))

    # 4 corner brackets that carry the ESP32-S3 (outside the header rows' length),
    # with a 45-degree underside so they print without support
    for sx in (1, -1):
        for sy in (1, -1):
            y_in = BOARD_W / 2 - 4.0
            prof = (cq.Workplane("XZ")
                    .polyline([(IN_L / 2 + 0.5, Z_BOARD - BRACKET_D - 3.0), (IN_L / 2 + 0.5, Z_BOARD),
                               (IN_L / 2 - BRACKET_D, Z_BOARD), (IN_L / 2 - BRACKET_D, Z_BOARD - 3.0)]).close()
                    .extrude(-(IN_W / 2 + 0.5 - y_in)).translate((0, y_in, 0)))
            if sx < 0:
                prof = prof.mirror("YZ")
            if sy < 0:
                prof = prof.mirror("XZ")
            body = body.union(prof)

    # sensor window in the floor (MAX30102 chip touches the skin)
    body = body.cut(box(MAX_WIN_L, MAX_WIN_W, FLOOR_T + 1, X_MAX + MAX_WIN_OFFSET_X, 0, -0.5)
                    .edges("|Z").fillet(1.0))

    # locating fences on the floor (1.2 mm high) around MAX, MPU, motor
    def fence(l, w, x, y=0):
        outer = box(l + 2 * 0.3 + 1.6, w + 2 * 0.3 + 1.6, 1.2, x, y, FLOOR_T)
        inner = box(l + 2 * 0.3, w + 2 * 0.3, 1.4, x, y, FLOOR_T - 0.1)
        return outer.cut(inner)
    body = body.union(fence(MAX_L, MAX_W, X_MAX))
    body = body.union(fence(MPU_L, MPU_W, X_MPU))
    ring = (cq.Workplane("XY").circle(MOTOR_D / 2 + 0.3 + 0.8).circle(MOTOR_D / 2 + 0.3)
            .extrude(1.2).translate((X_MOTOR, 0, FLOOR_T)))
    body = body.union(ring)

    # ESP32-S3 USB-C openings, +X end: a rounded opening per port, centred on the
    # connector, big enough for the cable's plug body (they merge if they overlap)
    for y in USB_PORTS_Y:
        hole = (box(WALL * 3, USB_PLUG_W, USB_PLUG_H, OUT_L / 2 - WALL / 2, y, Z_USB - USB_PLUG_H / 2)
                .edges("|X").fillet(1.5))
        body = body.cut(hole)
    # TP4056 USB-C port, -X end
    tp_port_z = Z_PLATE_TOP + 1.4
    body = body.cut(box(WALL * 3, 10.5, 4.4, -OUT_L / 2, 0, tp_port_z).edges("|X").fillet(1.2))
    # slide-switch actuator slot in the -X end wall (switch stands upright, slides up/down)
    body = body.cut(box(WALL * 3, 2.6, 5.6, -OUT_L / 2, Y_SW, Z_SW + SW_L / 2 - 2.8))
    # lid pry notch, -X end top rim
    body = body.cut(box(WALL * 3, 8.0, 1.2, -OUT_L / 2, 0, BODY_H - 1.2))

    if STRAP_MODE != "integrated":
        return body

    # strap B holes
    y = HOLES_FROM
    while y <= HOLES_TO + 1e-6:
        body = body.cut(cq.Workplane("XY").center(0, -(OUT_W / 2 + y)).circle(HOLE_D / 2)
                        .extrude(STRAP_T + 2).translate((0, 0, -1)))
        y += HOLE_STEP
    # strap A peg (on the outer face, points away from the skin)
    yp = OUT_W / 2 + PEG_AT
    peg = (cq.Workplane("XY").center(0, yp).circle(PEG_D / 2).extrude(STRAP_T + 0.2)
           .translate((0, 0, STRAP_T - 0.1)))
    head = (cq.Workplane("XY").center(0, yp).circle(PEG_HEAD_D / 2).extrude(PEG_HEAD_T)
            .translate((0, 0, 2 * STRAP_T + 0.1)).faces(">Z").edges().chamfer(0.5))
    cone = (cq.Workplane("XY").center(0, yp).circle(PEG_D / 2).workplane(offset=0.6)
            .circle(PEG_HEAD_D / 2).loft().translate((0, 0, 2 * STRAP_T - 0.5)))
    body = body.union(peg).union(cone).union(head)
    return body


def make_lid():
    lid = rbox(OUT_L, OUT_W, LID_T, CORNER_R).faces(">Z").edges().fillet(0.8)
    # lips on the long sides only (the board / USB-C use the ends)
    lip_len = IN_L - 16.0
    for s in (1, -1):
        y = s * (IN_W / 2 - LID_FIT - LID_LIP_T / 2)
        lid = lid.union(box(lip_len, LID_LIP_T, LID_LIP_H, 0, y, -LID_LIP_H))
    # small dots so the lid also presses the board down onto its foam tape
    for x in (-25.0, 25.0):
        for y in (-8.0, 8.0):
            lid = lid.union(box(3, 3, 0.6, x, y, -0.6))
    return lid  # lid sits with its plate on z=[0,LID_T]; lips hang below


def make_plate():
    """mid plate: spans the column between the header rows, rests on the 4 posts"""
    plate = box(IN_L - 0.6, COLUMN_W, PLATE_T)
    return plate.edges("|Z").fillet(1.5)


def placeholders():
    """simple blocks for the electronics, for fit checks (not printed)"""
    win_x = X_MAX + MAX_WIN_OFFSET_X
    parts = {
        "MAX30102": box(MAX_L, MAX_W, MAX_T - 1.5, X_MAX, 0, FLOOR_T)
                    .union(box(5.6, 3.3, 1.5, win_x, 0, FLOOR_T - 1.5 + 0.35)),  # chip pokes down
        "MPU6050": box(MPU_L, MPU_W, MPU_T, X_MPU, 0, FLOOR_T),
        "motor": cq.Workplane("XY").circle(MOTOR_D / 2).extrude(MOTOR_T).translate((X_MOTOR, 0, FLOOR_T)),
        "LiPo": box(BATT_L, BATT_W, BATT_T, X_BATT, 0, Z_PLATE_TOP),
        "TP4056": box(TP_L, TP_W, TP_T, X_TP, 0, Z_PLATE_TOP),
        "switch": box(SW_W, SW_H, SW_L, X_SW, Y_SW, Z_SW),
        "ESP32-S3": box(BOARD_L, BOARD_W, BOARD_T, 0, 0, Z_BOARD)
                    .union(box(BOARD_L - 10, BOARD_W - 1, BOARD_TOP_H - 0.3, -3, 0, Z_BOARD + BOARD_T))
                    .union(*[box(7.5, USB_C_W, USB_C_H, BOARD_L / 2 - 3.75 + USB_C_OVERHANG, y, Z_BOARD + BOARD_T)
                             for y in USB_PORTS_Y]),
        "headers+Dupont": box(HEADER_LEN, 2.54, HEADER_SPACER, HEADER_X, HEADER_Y, Z_BOARD - HEADER_SPACER)
                    .union(box(HEADER_LEN, 2.54, HEADER_SPACER, HEADER_X, -HEADER_Y, Z_BOARD - HEADER_SPACER))
                    .union(box(HEADER_LEN, DUPONT_W, DUPONT_LEN, HEADER_X, HEADER_Y, Z_DUPONT_BOTTOM))
                    .union(box(HEADER_LEN, DUPONT_W, DUPONT_LEN, HEADER_X, -HEADER_Y, Z_DUPONT_BOTTOM)),
    }
    return parts


def main():
    OUT.mkdir(exist_ok=True)
    body, lid, plate = make_body(), make_lid(), make_plate()
    lid_in_place = lid.translate((0, 0, BODY_H))
    plate_in_place = plate.translate((0, 0, Z_L1_TOP))
    lid_print = lid.rotate((0, 0, 0), (1, 0, 0), 180).translate((0, 0, LID_T))  # plate on the bed

    parts_out = [("lid", lid_print), ("mid_plate", plate)]
    if STRAP_MODE == "integrated":
        parts_out.insert(0, ("band_body_TPU", body))
    else:
        sa, sb = make_sep_strap(SEP_A_LEN, "A"), make_sep_strap(SEP_B_LEN, "B")
        straps = sa.translate((-SEP_STRAP_W / 2 - 4, 0, 0)).union(sb.translate((SEP_STRAP_W / 2 + 4, 0, 0)))
        parts_out = [("box_TPU", body), ("straps_TPU_A_and_B", straps)] + parts_out
    for name, shape in parts_out:
        cq.exporters.export(shape, str(OUT / f"{name}.stl"), tolerance=0.02, angularTolerance=0.15)
        cq.exporters.export(shape, str(OUT / f"{name}.step"))

    asm = cq.Assembly(name="breath_band")
    asm.add(body, name="body", color=cq.Color(0.15, 0.55, 0.6, 1))
    asm.add(plate_in_place, name="mid_plate", color=cq.Color(0.85, 0.85, 0.85, 1))
    asm.add(lid_in_place, name="lid", color=cq.Color(0.2, 0.7, 0.75, 0.6))
    colors = {"MAX30102": (0.5, 0.1, 0.6), "MPU6050": (0.1, 0.3, 0.8), "motor": (0.7, 0.7, 0.7),
              "LiPo": (0.9, 0.7, 0.1), "TP4056": (0.1, 0.4, 0.9), "switch": (0.2, 0.2, 0.2),
              "ESP32-S3": (0.1, 0.1, 0.1), "headers+Dupont": (0.85, 0.2, 0.2)}
    for name, shape in placeholders().items():
        asm.add(shape, name=name, color=cq.Color(*colors[name], 1))
    asm.save(str(OUT / "assembly_with_parts.step"))

    print(f"Housing outside: {OUT_L:.1f} x {OUT_W:.1f} x {BODY_H + LID_T:.1f} mm (with lid)")
    print(f"USB-C centre z={Z_USB:.1f}, opening z={Z_USB - USB_PLUG_H / 2:.1f}..{Z_USB + USB_PLUG_H / 2:.1f}, rim z={BODY_H:.1f}")
    print(f"Board PCB bottom at z={Z_BOARD:.1f}, Dupont plugs end at z={Z_DUPONT_BOTTOM:.1f} "
          f"(wire-bend gap {Z_DUPONT_BOTTOM - FLOOR_T:.1f} mm), column between rows {COLUMN_W:.1f} mm")
    if STRAP_MODE == "integrated":
        print(f"Print footprint (body + straps): {OUT_L:.0f} x {OUT_W + STRAP_A_LEN + STRAP_B_LEN:.0f} mm")
    else:
        print(f"Box footprint: {OUT_L:.0f} x {OUT_W + 2 * (LUG_GAP + LUG_BAR_T):.0f} mm; straps: "
              f"{2 * SEP_STRAP_W + 8:.0f} x {SEP_B_LEN:.0f} mm")
    if STRAP_MODE == "integrated":
        lo, hi = OUT_W + PEG_AT + HOLES_FROM, OUT_W + PEG_AT + HOLES_TO
    else:
        span = OUT_W + 2 * (LUG_GAP + LUG_BAR_T)
        a_eff = SEP_A_LEN - 8.0 - (ANCHOR_HOLES[0] + ANCHOR_LOOP)
        b_lo, b_hi = 60.0 - (ANCHOR_HOLES[0] + ANCHOR_LOOP), (SEP_B_LEN - 8.0) - (ANCHOR_HOLES[0] + ANCHOR_LOOP)
        lo, hi = span + a_eff + b_lo, span + a_eff + b_hi
    print(f"Fits arm circumference ~{lo:.0f}-{hi:.0f} mm")
    print(f"Files in {OUT}")
    return body, lid_in_place, plate_in_place


if __name__ == "__main__":
    main()
