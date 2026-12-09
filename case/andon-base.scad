// claude-andon base: box for the PCB (pcb/claudeandon, 59.5 x 59 mm) with
// the BEM-X-50 tower light screwed onto the lid.
//
//   openscad -o box.stl      -D 'part="box"'      andon-base.scad
//   openscad -o lid.stl      -D 'part="lid"'      andon-base.scad
//   openscad -o riser.stl    -D 'part="riser"'    andon-base.scad
//   openscad -o template.stl -D 'part="template"' andon-base.scad   (print first!)
//
// Print the box open side up, the lid top side down. No supports needed.
// Tower mounting: drop an M4 lock nut into each of the 3 head recesses on top
// of the foot, then push M4x20 screws (with washer) up from under the lid,
// through lid and riser, into the nuts. Then screw the lid onto the box.
// The template is a 1.2 mm disc with the exact tower hole pattern (no slots):
// hold it against the tower foot before printing the lid, fix tower_* if needed.
//
// Coordinates: board coordinates (bx, by) are KiCad's, origin at the board's
// top-left corner, by growing towards the front. "Back" is the USB side.

part = "assembly";   // box | lid | riser | template | assembly

/* [Tower light] */
tower_d          = 60;      // foot diameter (measured 59.7)
tower_foot_h     = 11;      // foot height; the screw bosses are tower_foot_h - 5 thick (5 mm head recess on top)
tower_pcd        = 42.5;    // hole circle diameter (from the top-down photo, +-1 mm)
tower_hole_d     = 4.5;     // M4 clearance
tower_angles     = [60, 180, 300];  // hole angles, 0 = right, CCW
tower_rotate     = 0;       // turn the whole pattern
slot_deg         = 4;       // lid slots tolerate +-this many degrees ...
slot_radial      = 0.75;    // ... and +-this much hole-circle radius (M4 washer still covers)
cable_hole_d     = 14;      // foot's own cable hole is 13
riser_h          = 6;       // spacer under the foot so M4x20 screws end flush (0 = no riser)

/* [PCB] */
pcb_w            = 59.5;
pcb_h            = 59;
pcb_t            = 1.6;
pcb_holes        = [[3.5, 3.5], [55.5, 4.0], [3.5, 55.5], [55.5, 55.0]];
usb_bx           = 16.38;   // centre of the Nano's USB socket
nano_header_h    = 8.5;     // female header height (Nano sits on top of it)
dc_bx            = 42;      // DC jack position along the back wall

/* [Box] */
wall             = 2.4;
floor_t          = 2;
gap_left         = 8.5;     // room for the lid screw posts
gap_right        = 12;      // room for the tower wires into the terminals
gap_back         = 3.5;     // the Nano's USB socket overhangs the board by 2.5 mm
gap_front        = 1;
inner_h          = 27;      // floor to lid (M4 screw heads hang ~3.5 mm below the lid)
standoff_h       = 5;
standoff_d       = 6.5;
screw_pilot_d    = 2.6;     // PCB standoffs: 2.9 mm self-tapping screws (DIN 7981)
post             = 7.5;     // lid screw posts (square, in the corners)
insert_d         = 4.0;     // lid posts: M3 x 5.7 heat-set insert (ruthex-style), hole 4.0
insert_depth     = 7;       // insert length + 1.3 mm room for melt
corner_r         = 3;

/* [Openings] */
usb_slot_w       = 12.5;    // open to the top, the lid closes it
dc_hole_d        = 8.2;     // Delock 89910: 5/16"-32 thread (7.9 mm). Drill up if needed
dc_z             = 17;      // DC jack centre height above the box bottom
label            = "claude-andon";

/* [Lid] */
lid_t            = 3;
lip_h            = 2;
lip_w            = 1.2;
fit              = 0.3;     // clearance lip <-> wall
lid_screw_d      = 3.4;

$fn = 64;

// ---------------------------------------------------------------- derived
ix = gap_left + pcb_w + gap_right;      // cavity
iy = gap_back + pcb_h + gap_front;
ox = ix + 2 * wall;
oy = iy + 2 * wall;
oh = floor_t + inner_h;
pcb_z = floor_t + standoff_h;           // underside of the PCB
usb_z = pcb_z + pcb_t + nano_header_h + pcb_t + 2;   // centre of the USB socket

// board coordinates -> box coordinates (origin = outer corner, front-left)
function b2c(bx, by) = [wall + gap_left + bx, wall + gap_front + pcb_h - by];

post_xy = [for (x = [wall + post / 2, ox - wall - post / 2])
           for (y = [wall + post / 2, oy - wall - post / 2]) [x, y]];

module rbox(x, y, h, r) {
    linear_extrude(h)
        offset(r) offset(-r) square([x, y]);
}

// ---------------------------------------------------------------- box
module box() {
    difference() {
        union() {
            difference() {
                rbox(ox, oy, oh, corner_r);
                translate([wall, wall, floor_t]) cube([ix, iy, oh]);
            }
            // PCB standoffs
            for (h = pcb_holes)
                translate([each b2c(h[0], h[1]), 0])
                    cylinder(d = standoff_d, h = pcb_z);
            // lid screw posts
            for (p = post_xy)
                translate([p[0] - post / 2, p[1] - post / 2, 0])
                    cube([post, post, oh]);
        }
        // pilot holes
        for (h = pcb_holes)
            translate([each b2c(h[0], h[1]), floor_t])
                cylinder(d = screw_pilot_d, h = pcb_z);
        for (p = post_xy) {
            // heat-set insert at the top, screw run-out below it
            translate([p[0], p[1], oh - insert_depth]) cylinder(d = insert_d, h = insert_depth + 1);
            translate([p[0], p[1], oh - insert_depth - 6]) cylinder(d = 3.2, h = 6.01);
        }
        // USB slot, open to the top
        translate([b2c(usb_bx, 0)[0] - usb_slot_w / 2, oy - wall - 1, usb_z - 5])
            cube([usb_slot_w, wall + 2, oh]);
        // DC jack
        translate([b2c(dc_bx, 0)[0], oy + 1, dc_z])
            rotate([90, 0, 0]) cylinder(d = dc_hole_d, h = wall + 2);
        // label on the front
        translate([ox / 2, 0.6, oh / 2])
            rotate([90, 0, 0])
                linear_extrude(1)
                    text(label, size = 5, halign = "center", valign = "center",
                         font = "Liberation Sans:style=Bold");
    }
}

// ---------------------------------------------------------------- tower pattern
module tower_pattern_2d(sd = slot_deg, sr = slot_radial) {
    translate([ox / 2, oy / 2]) rotate(tower_rotate) {
        circle(d = cable_hole_d);
        for (a = tower_angles)
            hull()
                for (da = [-sd, sd], dr = [-sr, sr])
                    rotate(a + da) translate([tower_pcd / 2 + dr, 0])
                        circle(d = tower_hole_d);
    }
}

// ---------------------------------------------------------------- lid
// Modelled the way it sits on the box (top face at z = lid_t); print upside down.
module lid() {
    lx = ix - 2 * fit;
    ly = iy - 2 * fit;
    difference() {
        union() {
            rbox(ox, oy, lid_t, corner_r);
            // locating lip just inside the walls
            translate([wall + fit, wall + fit, -lip_h])
                difference() {
                    cube([lx, ly, lip_h]);
                    translate([lip_w, lip_w, -1]) cube([lx - 2 * lip_w, ly - 2 * lip_w, lip_h + 2]);
                }
        }
        // lip must clear the posts and the USB plug
        for (p = post_xy)
            translate([p[0] - post / 2 - fit, p[1] - post / 2 - fit, -lip_h - 1])
                cube([post + 2 * fit, post + 2 * fit, lip_h + 1]);
        translate([b2c(usb_bx, 0)[0] - usb_slot_w / 2 - 1, oy - wall - lip_w - 1, -lip_h - 1])
            cube([usb_slot_w + 2, lip_w + 2, lip_h + 1]);
        // lid screws (M3 x 10 cheese head into the inserts)
        for (p = post_xy)
            translate([p[0], p[1], -lip_h - 1]) cylinder(d = lid_screw_d, h = lid_t + lip_h + 2);
        // tower
        translate([0, 0, -lip_h - 1]) linear_extrude(lid_t + lip_h + 2) tower_pattern_2d();
    }
}

// ---------------------------------------------------------------- template
module template() {
    difference() {
        translate([ox / 2, oy / 2, 0]) cylinder(d = tower_d, h = 1.2);
        translate([0, 0, -1]) linear_extrude(3.2) tower_pattern_2d(0, 0);  // exact holes
        // notch marks angle 0 so you know how the template maps onto the lid
        translate([ox / 2 + tower_d / 2 - 3, oy / 2 - 1, -1]) cube([4, 2, 3.2]);
    }
}

// ---------------------------------------------------------------- assembly preview
// ---------------------------------------------------------------- riser
// Spacer between lid and tower foot. With M4x20 screws pushed up from under
// the lid and lock nuts in the foot's head recesses: 3 lid + 6 riser + 6 boss
// + 5 nut = 20, so the screw tips end flush with the top of the foot.
module riser() {
    difference() {
        translate([ox / 2, oy / 2, 0]) cylinder(d = tower_d, h = riser_h);
        translate([0, 0, -1]) linear_extrude(riser_h + 2) tower_pattern_2d();
    }
}

module pcb_dummy() {
    translate([each b2c(0, pcb_h), pcb_z]) color("darkgreen") cube([pcb_w, pcb_h, pcb_t]);
    // Nano on its headers
    translate([each b2c(usb_bx - 9, 43), pcb_z + pcb_t + nano_header_h])
        color("royalblue") cube([18, 45.5, pcb_t]);
    translate([b2c(usb_bx, 0)[0] - 4, b2c(0, -2.5)[1] - 9, usb_z - 2])
        color("silver") cube([8, 9, 4]);
    // terminals
    translate([each b2c(pcb_w - 10.5, 48.5), pcb_z + pcb_t])
        color("limegreen") cube([9.8, 38, 10]);
}

if (part == "box") box();
else if (part == "lid") translate([0, oy, lid_t]) rotate([180, 0, 0]) lid();
else if (part == "riser") translate([-ox / 2 + tower_d / 2, -oy / 2 + tower_d / 2, 0]) riser();
else if (part == "template") translate([-ox / 2 + tower_d / 2, -oy / 2 + tower_d / 2, 0]) template();
else {
    color("lightgray", 0.9) box();
    pcb_dummy();
    translate([0, 0, oh + 5]) color("white", 0.8) lid();
    translate([0, 0, oh + 5 + lid_t + 2]) color("gray") riser();
    translate([ox / 2, oy / 2, oh + 5 + lid_t + 2 + riser_h + 2]) color("ivory", 0.6) cylinder(d = tower_d, h = tower_foot_h);
}

echo(str("box outer: ", ox, " x ", oy, " x ", oh, " mm (+", lid_t, " mm lid)"));
