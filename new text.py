"""Drone Blaster - a 3D arcade FPS.

Install:  pip install ursina
Run:      python drone_blaster.py
"""
import math
import random

from PIL import Image, ImageDraw
from ursina import *
from ursina.models.procedural.cone import Cone
from ursina.models.procedural.cylinder import Cylinder
from panda3d.core import Filename, PTA_LVecBase3f
import array, os, tempfile, wave

# per-pixel lighting: moon, 8 coloured lamps, muzzle flash, shine and haze
lit = Shader(language=Shader.GLSL, vertex="""#version 150
uniform mat4 p3d_ModelViewProjectionMatrix, p3d_ModelMatrix;
in vec4 p3d_Vertex, p3d_Color;
in vec3 p3d_Normal;
in vec2 p3d_MultiTexCoord0;
uniform vec2 texture_scale, texture_offset;
out vec2 uv; out vec3 world, normal; out vec4 vcol;
void main() {
    gl_Position = p3d_ModelViewProjectionMatrix * p3d_Vertex;
    world = (p3d_ModelMatrix * p3d_Vertex).xyz;
    normal = transpose(inverse(mat3(p3d_ModelMatrix))) * p3d_Normal;
    uv = p3d_MultiTexCoord0 * texture_scale + texture_offset;
    vcol = p3d_Color;
}""", fragment="""#version 150
uniform sampler2D p3d_Texture0;
uniform vec4 p3d_ColorScale;
uniform vec3 eye, lamp_pos[8], lamp_col[8], flash_pos, flash_col;
in vec2 uv; in vec3 world, normal; in vec4 vcol;
out vec4 frag;
vec3 n, v, base;
vec3 point(vec3 pos, vec3 col) {
    vec3 d = pos - world;
    float dist = length(d);
    vec3 l = d / dist;
    float fall = 1.0 / (1.0 + .012 * dist * dist);
    float shine = pow(max(dot(n, normalize(l + v)), 0.0), 48.0);
    return col * fall * (base * max(dot(n, l), 0.0) * 2.0 + shine);
}
void main() {
    vec4 t = texture(p3d_Texture0, uv) * p3d_ColorScale * vcol;
    base = t.rgb;
    v = normalize(eye - world);
    n = length(normal) > .1 ? normalize(normal)
                            : normalize(cross(dFdx(world), dFdy(world)));
    if (dot(n, v) < 0.0) n = -n;
    vec3 moon = normalize(vec3(.4, .8, .3));
    vec3 c = base * mix(vec3(.18, .12, .25), vec3(.35, .4, .6), n.y * .5 + .5);
    c += base * max(dot(n, moon), 0.0) * vec3(.5, .55, .75);
    c += vec3(.4, .5, .8) * pow(max(dot(n, normalize(moon + v)), 0.0), 60.0) * .5;
    for (int i = 0; i < 8; i++) c += point(lamp_pos[i], lamp_col[i]);
    c += point(flash_pos, flash_col);
    c += vec3(.1, .25, .4) * pow(1.0 - max(dot(n, v), 0.0), 4.0);
    float fog = 1.0 - exp(-length(eye - world) * .007);
    frag = vec4(mix(c, vec3(.08, .02, .14), fog), t.a);
}""", default_input={"texture_scale": Vec2(1, 1), "texture_offset": Vec2(0, 0)})

# bloom (neon glow) and vignette; press P to toggle
post = Shader(language=Shader.GLSL, fragment="""#version 150
uniform sampler2D tex;
in vec2 uv;
out vec4 color;
void main() {
    vec3 c = texture(tex, uv).rgb, glow = vec3(0);
    for (int i = 0; i < 24; i++) {
        float a = float(i) * 2.39996, r = .002 + .0009 * float(i);
        glow += max(texture(tex, uv + vec2(cos(a), sin(a) * 1.7) * r).rgb - .6, 0.0);
    }
    c += glow * .11;
    c *= 1.0 - .45 * dot(uv - .5, uv - .5) * 2.0;
    color = vec4(c, 1);
}""")
from ursina.prefabs.first_person_controller import FirstPersonController

ARENA = 60          # half-width of the arena

# damage is per pellet; blast is the explosion radius
WEAPONS = [
    dict(name="PLASMA", mag=30, delay=.12, reload=1.2, damage=1, pellets=1,
         spread=.01, blast=0, size=(.12, .14, .6), hue=200),
    dict(name="SCATTER", mag=8, delay=.7, reload=1.6, damage=1, pellets=8,
         spread=.07, blast=0, size=(.2, .14, .55), hue=25),
    dict(name="RAILGUN", mag=5, delay=1.0, reload=2.0, damage=8, pellets=1,
         spread=0, blast=0, size=(.08, .1, 1.0), hue=120),
    dict(name="MISSILE", mag=3, delay=.9, reload=2.4, damage=6, pellets=1,
         spread=0, blast=6, size=(.25, .25, .8), hue=0),
]

# wave = first wave the enemy appears in
ENEMIES = {
    "drone":  dict(wave=1, hp=2,  speed=3.5, size=1.2, hue=0,   hit=12, points=100),
    "runner": dict(wave=1, hp=1,  speed=7.0, size=.7,  hue=55,  hit=8,  points=150),
    "gunner": dict(wave=2, hp=3,  speed=3.0, size=1.3, hue=200, hit=10, points=200),
    "bomber": dict(wave=3, hp=3,  speed=4.5, size=1.5, hue=25,  hit=35, points=250),
    "tank":   dict(wave=4, hp=18, speed=1.8, size=3.0, hue=290, hit=30, points=500),
}

app = Ursina(title="Drone Blaster")

# ---------- World ----------
def sky_texture():
    w, h = 2048, 1024
    img = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(img)
    stops = [(0, (2, 2, 10)), (.3, (12, 6, 35)), (.45, (80, 10, 90)),
             (.5, (0, 170, 190)), (1, (8, 4, 18))]
    for y in range(h):
        t = y / (h - 1)
        for (a, c1), (b, c2) in zip(stops, stops[1:]):
            if a <= t <= b:
                k = (t - a) / (b - a)
                draw.line([(0, y), (w, y)],
                          fill=tuple(int(i + (j - i) * k) for i, j in zip(c1, c2)))
    for _ in range(900):
        x, y = random.randrange(w), random.randrange(int(h * .35))
        draw.point((x, y), fill=(random.randint(150, 255),) * 3)
    return Texture(img)


def window_texture():
    img = Image.new("RGB", (64, 128), (18, 18, 35))
    draw = ImageDraw.Draw(img)
    for x in range(4, 60, 10):
        for y in range(4, 122, 10):
            lit_window = random.random() < .35
            draw.rectangle([x, y, x + 5, y + 5],
                           fill=random.choice([(0, 240, 255), (255, 40, 180), (255, 200, 60)])
                           if lit_window else (25, 28, 50))
    return Texture(img)


def backdrop(**kwargs):
    e = Entity(**kwargs)
    e.set_fog_off()  # keep distant scenery visible
    return e


Sky(texture=sky_texture(), color=color.white).set_fog_off()
scene.fog_color = color.hsv(275, .8, .2)
scene.fog_density = .008  # higher = shorter view

backdrop(model="sphere", position=(90, 85, 200), scale=22,
         color=color.hsv(45, .2, 1))

# city skyline outside the walls
windows = [window_texture() for _ in range(4)]
for i in range(70):
    a = math.tau * i / 70
    r, h = random.uniform(90, 120), random.uniform(12, 45)
    backdrop(model="cube", position=(math.sin(a) * r, h / 2, math.cos(a) * r),
             scale=(random.uniform(5, 9), h, random.uniform(5, 9)),
             texture=random.choice(windows))

def ground_texture():
    img = Image.effect_noise((1024, 1024), 25).point(lambda v: v // 6).convert("RGB")
    draw = ImageDraw.Draw(img)
    for i in range(0, 1025, 128):
        col = (0, 190, 220) if i % 256 == 0 else (190, 20, 140)
        draw.line([(i, 0), (i, 1023)], fill=col, width=4)
        draw.line([(0, i), (1023, i)], fill=col, width=4)
    return Texture(img)


land = ground_texture()
Entity(model="plane", scale=ARENA * 2, texture=land, collider="box", shader=lit)
Entity(model="plane", y=-.05, scale=600, texture=land, texture_scale=(5, 5), shader=lit)

NEON = [color.hsv(h, .9, 1) for h in (185, 315, 265, 45)]
for x in range(-48, 49, 24):  # street lamps
    for z in (-56, 56):
        for px, pz in ((x, z), (z, x)):
            Entity(model="cube", position=(px, 3, pz), scale=(.25, 6, .25),
                   color=color.hsv(230, .2, .15))
            Entity(model="cube", position=(px, 6, pz), scale=(1.4, .25, 1.4),
                   color=random.choice(NEON))

walls = [Entity(position=(x, 30, z), scale=(sx, 60, sz), model="cube",
                collider="box", visible_self=False)
         for x, z, sx, sz in [(0, ARENA, ARENA * 2, 1), (0, -ARENA, ARENA * 2, 1),
                              (ARENA, 0, 1, ARENA * 2), (-ARENA, 0, 1, ARENA * 2)]]

def stone_texture():  # dark metal tech panels
    img = Image.new("RGB", (256, 256), (28, 30, 48))
    draw = ImageDraw.Draw(img)
    for x in range(0, 256, 64):
        for y in range(0, 256, 64):
            draw.rectangle([x + 3, y + 3, x + 60, y + 60], outline=(75, 80, 120), width=3)
            draw.line([(x + 12, y + 46), (x + 40, y + 46)], fill=(0, 220, 255), width=3)
    return Texture(img)


stone = stone_texture()
rng = random.Random(7)  # same map every game
for gx in range(-48, 49, 16):
    for gz in range(-48, 49, 16):
        if gx == 0 and gz == 0:
            continue
        h = rng.choice([2, 3.5, 5])
        x, z = gx + rng.uniform(-4, 4), gz + rng.uniform(-4, 4)
        w, depth = rng.uniform(3, 6), rng.uniform(3, 6)
        Entity(model="cube", position=(x, h / 2, z), scale=(w, h, depth),
               texture=stone, texture_scale=(w / 4, h / 4), collider="box", shader=lit)
        Entity(model="cube", position=(x, h - .1, z), scale=(w + .25, .24, depth + .25),
               color=rng.choice(NEON))

positions, colours = PTA_LVecBase3f(), PTA_LVecBase3f()
spots = [(x, z) for x in (-24, 0, 24) for z in (-24, 0, 24) if x or z]
tints = [(0, .9, 1), (1, .1, .7), (.55, .2, 1), (1, .6, .15)]
for i, (x, z) in enumerate(spots):
    r, g, b = tints[i % 4]
    positions.push_back(Vec3(x, 5.5, z))
    colours.push_back(Vec3(r, g, b) * 1.6)
    Entity(model="cube", position=(x, 2.75, z), scale=(.2, 5.5, .2),
           color=color.hsv(230, .2, .3), shader=lit)
    Entity(model="sphere", position=(x, 5.6, z), scale=.55, color=Color(r, g, b, 1))
scene.set_shader_input("lamp_pos", positions)
scene.set_shader_input("lamp_col", colours)
scene.set_shader_input("flash_pos", Vec3(0, 0, 0))
scene.set_shader_input("flash_col", Vec3(0, 0, 0))
scene.set_shader_input("eye", Vec3(0, 2, 0))
camera.shader = post


# ---------- Sound (generated, no downloads) ----------
def make_sound(name, seconds, freq, noise, volume=.5):
    rate, phase, low = 22050, 0, 0
    data = array.array("h")
    total = int(rate * seconds)
    for i in range(total):
        k = 1 - i / total
        phase += math.tau * freq * (.3 + .7 * k) / rate
        low += .35 * (random.uniform(-1, 1) - low)
        v = math.sin(phase) * (1 - noise) + low * 2 * noise
        data.append(int(max(-1, min(1, v * k * k * volume)) * 32000))
    path = os.path.join(tempfile.gettempdir(), f"dblaster_{name}.wav")
    with wave.open(path, "wb") as f:
        f.setnchannels(1)
        f.setsampwidth(2)
        f.setframerate(rate)
        f.writeframes(data.tobytes())
    return app.loader.loadSfx(Filename.from_os_specific(path))


SFX = {"PLASMA": make_sound("plasma", .16, 620, .25, .4),
       "SCATTER": make_sound("scatter", .4, 90, .85, .8),
       "RAILGUN": make_sound("rail", .6, 1400, .35, .6),
       "MISSILE": make_sound("missile", .7, 70, .7, .8),
       "boom": make_sound("boom", .8, 50, .8, .7),
       "reload": make_sound("reload", .12, 240, .5),
       "step": make_sound("step", .09, 80, .9, .25)}


# ---------- Player and gun ----------
player = FirstPersonController(speed=8, position=(0, 0, 0))
player.cursor.color = color.white
player.gravity = 0          # vertical movement is handled in move_vertical()
player.jump = lambda: None  # replaces the built-in single jump
GRAVITY, JUMP_SPEED = 25, 12.5

DARK = color.hsv(220, .15, .18)
METAL = color.hsv(215, .12, .45)
WOOD = color.hsv(25, .7, .45)
gun = Entity(parent=camera, position=(.35, -.3, .7))


def box(model, pos, size, col, tilt=0):
    Entity(parent=model, model="cube", position=pos, scale=size,
           color=col, rotation_x=tilt, shader=lit)


def tube(model, pos, width, length, col):
    """A cylinder pointing forward, starting at pos."""
    Entity(parent=model, model=Cylinder(12), position=pos,
           scale=(width, length, width), rotation_x=90, color=col, shader=lit)


def glow(model, pos, size, col, shape="cube"):
    return Entity(parent=model, model=shape, position=pos, scale=size, color=col)


models = [Entity(parent=gun) for _ in range(4)]
plasma, scatter, rail, missile = models

# plasma rifle
box(plasma, (0, 0, 0), (.11, .13, .45), DARK)
box(plasma, (0, .08, -.03), (.07, .05, .34), METAL)
tube(plasma, (0, 0, .22), .06, .28, METAL)
for z in (.28, .36, .44):
    tube(plasma, (0, 0, z), .11, .025, color.cyan)
for x in (-.058, .058):
    glow(plasma, (x, .02, 0), (.008, .025, .36), color.cyan)
# scatter cannon
box(scatter, (0, 0, -.02), (.18, .13, .4), DARK)
for x in (-.055, .055):
    tube(scatter, (x, .01, .15), .09, .45, METAL)
    tube(scatter, (x, .01, .58), .1, .03, color.orange)
glow(scatter, (0, .08, .02), (.1, .015, .28), color.orange)
# railgun
box(rail, (0, 0, -.08), (.11, .13, .42), DARK)
for y in (-.04, .06):
    box(rail, (0, y, .55), (.05, .025, .9), METAL)
for z in (.25, .45, .65, .85):
    glow(rail, (0, .01, z), (.03, .06, .06), color.violet)
tube(rail, (0, .14, -.18), .07, .3, DARK)
tube(rail, (0, .14, .121), .055, .006, color.violet)
# missile launcher
box(missile, (0, 0, 0), (.24, .2, .65), DARK)
for x in (-.06, .06):
    for y in (-.05, .05):
        tube(missile, (x, y, .3), .08, .08, METAL)
        glow(missile, (x, y, .385), .05, color.red, "sphere")
glow(missile, (0, .11, 0), (.1, .012, .4), color.red)

for model in models:
    box(model, (0, -.13, -.14), (.06, .17, .08), DARK, 15)  # grip

RUBBER = color.hsv(230, .2, .09)
for model, accent, front in zip(models, (color.cyan, color.orange,
                                         color.violet, color.red), (.2, .22, .2, .3)):
    for i in range(9):  # top rail teeth
        box(model, (0, .1, -.18 + i * .045), (.045, .018, .022), RUBBER)
    for side in (-1, 1):
        box(model, (side * .068, 0, -.08), (.012, .08, .17), METAL)
        for i in range(4):  # cooling vents
            box(model, (side * .077, .005, -.13 + i * .035), (.008, .055, .012), RUBBER)
        for z in (-.17, .01):  # screws
            glow(model, (side * .078, -.032, z), .012, color.light_gray, "sphere")
        for i in range(3):  # charge lights
            glow(model, (side * .078, .042, -.02 + i * .022), (.006, .008, .014), accent)
        tube(model, (side * .05, -.06, -.02), .016, front, RUBBER)  # cable
    box(model, (0, -.11, -.075), (.015, .012, .09), METAL)  # trigger guard
    box(model, (0, -.085, -.085), (.012, .045, .012), METAL, 20)
    for x in (-.03, .03):  # holographic sight
        box(model, (x, .15, -.1), (.008, .07, .03), DARK)
    box(model, (0, .187, -.1), (.068, .008, .03), DARK)
    glow(model, (0, .15, -.1), .007, accent, "sphere")

SKIN = color.hsv(22, .4, .62)


def arm(side):
    h = Entity(parent=gun)
    box(h, (side * .035, 0, 0), (.075, .075, .1), RUBBER)
    for i in range(4):  # fingers
        box(h, (-side * .02, -.028 + i * .022, .048), (.07, .018, .03), SKIN)
    box(h, (side * .09, -.07, -.14), (.09, .09, .26), DARK, -28)
    box(h, (side * .15, -.17, -.33), (.11, .11, .24), DARK, -28)
    return h


right_hand, left_hand = arm(1), arm(-1)
right_hand.position = (.02, -.14, -.15)
left_hand.position = (-.05, -.08, .2)

# removable energy cells and the hand that swaps them
CELL_HOME = [Vec3(0, -.12, .06), Vec3(0, -.12, .04), Vec3(0, -.12, -.02), Vec3(0, -.15, .08)]
cells = []
for model, home, col in zip(models, CELL_HOME, (color.cyan, color.orange,
                                                color.violet, color.red)):
    cell = Entity(parent=model, position=home)
    box(cell, (0, 0, 0), (.08, .15, .11), METAL)
    for x in (-.043, .043):
        glow(cell, (x, 0, 0), (.008, .11, .06), col)
    cells.append(cell)
hand = Entity(parent=gun, enabled=False)
box(hand, (-.03, -.09, 0), (.13, .07, .13), DARK)
for z in (-.04, 0, .04):
    box(hand, (.045, -.04, z), (.035, .11, .032), METAL)
box(hand, (-.14, -.2, -.1), (.1, .1, .34), DARK, -35)  # forearm
glow(hand, (-.09, -.05, 0), (.02, .012, .1), color.cyan)


def animate_reload(p):
    """p runs from 0 to 1 during a reload; 0 means not reloading."""
    pose = max(0, min(1, p / .2, (1 - p) / .2))  # turn gun to the player
    gun.x = .35 - .22 * pose
    gun.rotation_y = -30 * pose
    gun.rotation_z = -35 * pose
    drop = 0
    if .2 < p <= .45:    # pull out the empty cell
        drop = (p - .2) / .25
    elif .45 < p < .75:  # bring in a fresh one
        drop = (.75 - p) / .3
    cell = cells[s.weapon]
    cell.position = CELL_HOME[s.weapon] + Vec3(-.15, -.45, 0) * drop
    hand.enabled = .15 < p < .85
    hand.position = cell.position
    return pose


MUZZLE_Z = [1.18, 1.34, 1.72, 1.3]
muzzle = Entity(parent=camera, model="sphere", position=(.35, -.28, 1.18),
                scale=.09, color=color.yellow, enabled=False)

# ---------- HUD ----------
hud = Text(position=(-.85, .47), scale=1.3, color=color.cyan)
marker = Text("X", origin=(0, 0), scale=1.6, color=color.red, enabled=False)
message = Text(origin=(0, 0), position=(0, .15), scale=2)

# ---------- Game state ----------
drones = []
bullets = []  # enemy shots


class State:
    pass


s = State()


def part(parent, pos, size, col, model="cube", **kw):
    return Entity(parent=parent, model=model, position=pos, scale=size,
                  color=col, shader=lit, **kw)


def rotor(d, x, z):
    part(d.body, (x / 2, .08, z / 2), (abs(x), .07, .07), DARK,
         rotation_y=-45 if x * z > 0 else 45)
    hub = Entity(parent=d.body, position=(x, .2, z))
    part(hub, (0, -.07, 0), (.14, .14, .14), METAL, "sphere")
    for turn in (0, 90):
        part(hub, (0, 0, 0), (.6, .015, .06), color.light_gray, rotation_y=turn)
    d.rotors.append(hub)


def build_robot(d, kind, col):
    d.body, d.rotors = Entity(parent=d), []
    b = d.body
    if kind == "tank":
        part(b, (0, 0, 0), (.9, .35, 1.1), col)
        for x in (-.55, .55):
            part(b, (x, -.18, 0), (.25, .3, 1.25), DARK)
            for z in (-.45, -.15, .15, .45):
                part(b, (x * 1.25, -.18, z), (.06, .2, .2), METAL, "sphere")
        part(b, (0, .3, -.05), (.55, .3, .55), METAL, "sphere")
        tube(b, (0, .3, .1), .14, .75, DARK)
    elif kind == "bomber":
        part(b, (0, 0, 0), (.85, .85, .85), DARK, "sphere")
        part(b, (0, 0, 0), (.9, .14, .9), col, "sphere")
        for x, y, z in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, -1)):
            part(b, (x * .46, y * .46, z * .46), (.13, .13, .13), METAL, "sphere")
        rotor(d, 0.001, 0)
    else:
        part(b, (0, 0, 0), (.6, .4, .9), METAL, "sphere")
        part(b, (0, .14, -.05), (.4, .2, .55), col, "sphere")
        if kind == "runner":
            for x in (-.5, .5):
                part(b, (x, 0, -.15), (.6, .04, .3), col, rotation_y=x * 50)
            part(b, (0, 0, -.5), (.18, .18, .25), color.cyan, "sphere")
        else:
            for x in (-.6, .6):
                for z in (-.5, .5):
                    rotor(d, x, z)
        if kind == "gunner":
            for x in (-.2, .2):
                tube(b, (x, -.2, 0), .1, .7, DARK)
    # glowing eye
    part(b, (0, .02, .48), (.24, .2, .12), DARK, "sphere")
    Entity(parent=b, model="sphere", position=(0, .02, .55), scale=.11, color=color.red)


def spawn_enemy(kind):
    e = ENEMIES[kind]
    # 20-40 units from the player, inside the walls
    while True:
        x = random.uniform(-ARENA + 3, ARENA - 3)
        z = random.uniform(-ARENA + 3, ARENA - 3)
        if 20 < distance_xz(Vec3(x, 0, z), player.position) < 40:
            break
    d = Entity(position=(x, 9, z), scale=e["size"])
    d.collider = BoxCollider(d, center=Vec3(0, 0, 0), size=Vec3(1.2, .8, 1.2))
    col = color.hsv(e["hue"], .75, .7)
    build_robot(d, kind, col)
    d.kind, d.base_color = kind, col
    d.hp, d.points, d.hit_damage = e["hp"], e["points"], e["hit"]
    d.speed = e["speed"] + s.wave * .15
    d.flash = 0
    d.fire_timer = random.uniform(1, 2.5)
    drones.append(d)


def spawn_wave():
    s.wave += 1
    kinds = [k for k, e in ENEMIES.items() if e["wave"] <= s.wave]
    new = [k for k in kinds if ENEMIES[k]["wave"] == s.wave]
    extra = random.choices([k for k in kinds if k != "tank"], k=3 + s.wave * 2)
    for kind in new + extra:
        spawn_enemy(kind)
    show_message(f"WAVE {s.wave}", 1.5)


def show_message(text, seconds=None):
    message.text = text
    s.message_time = seconds


def restart():
    for d in drones:
        destroy(d)
    drones.clear()
    for b in bullets:
        destroy(b)
    bullets.clear()
    s.mags = [w["mag"] for w in WEAPONS]
    s.weapon = 0
    equip(0)
    s.score = 0
    s.wave = 0
    s.health = 100
    s.cooldown = 0
    s.vy = s.jumps = 0
    s.kick = s.shake = s.marker_time = s.flash = s.step = 0
    s.reload = 0
    s.combo = 0
    s.combo_time = 0
    s.over = False
    player.position = (0, 0, 0)
    player.speed = 8
    player.mouse_sensitivity = Vec2(40, 40)
    mouse.locked = True
    spawn_wave()


def game_over():
    s.over = True
    player.speed = 0
    player.mouse_sensitivity = Vec2(0, 0)
    muzzle.enabled = False
    marker.enabled = False
    camera.position = (0, 0, 0)
    show_message(f"GAME OVER\nScore: {s.score}\nPress ENTER to play again")


def equip(index):
    w = WEAPONS[index]
    s.weapon = index
    s.reload = 0
    s.cooldown = .25
    cells[s.weapon if s.reload > 0 else index].position = CELL_HOME[index]
    for i, c_ in enumerate(cells):
        c_.position = CELL_HOME[i]
    hand.enabled = False
    for i, model in enumerate(models):
        model.enabled = i == index
    muzzle.z = MUZZLE_Z[index]
    gun.y = -.55  # raise the new weapon into view


def start_reload():
    w = WEAPONS[s.weapon]
    if s.reload <= 0 and s.mags[s.weapon] < w["mag"]:
        s.reload = w["reload"]
        SFX["reload"].play()


def damage(d, amount):
    d.hp -= amount
    d.flash = .08
    d.body.set_color_scale(3, 3, 3, 1)
    if d.hp <= 0:
        s.combo += 1
        s.combo_time = 3
        s.score += d.points * s.combo
        explode(d.world_position, d.base_color)
        SFX["boom"].play()
        drones.remove(d)
        destroy(d)


def sparks(pos, col, count=6):
    for _ in range(count):
        bit = Entity(model="cube", position=pos, scale=.09, color=col)
        fly = Vec3(random.uniform(-1, 1), random.uniform(0, 1.4), random.uniform(-1, 1))
        bit.animate_position(pos + fly, duration=.25, curve=curve.out_quad)
        bit.animate_scale(0, duration=.25)
        destroy(bit, delay=.3)


def puff(pos, col, size, time_alive):
    e = Entity(model="sphere", position=pos, scale=size * .2, color=col)
    e.animate_scale(size, duration=time_alive, curve=curve.out_expo)
    e.fade_out(duration=time_alive)
    destroy(e, delay=time_alive + .05)


def tracer(start, end):
    line = Entity(model=Mesh(vertices=[start, end], mode="line", thickness=3),
                  color=color.yellow)
    destroy(line, delay=.05)


def impact(hit):
    pos = hit.world_point + hit.world_normal * .03
    if hit.entity in drones:
        sparks(pos, hit.entity.base_color)
        marker.enabled = True
        s.marker_time = .1
    else:
        sparks(pos, color.orange, 4)
        puff(pos, color.light_gray, .7, .4)
        mark = Entity(model="sphere", position=pos, scale=.12, color=color.black)
        destroy(mark, delay=6)


def drop_magazine():
    mag = Entity(parent=camera, position=(.33, -.4, .65), model="cube",
                 scale=(.07, .18, .09), color=METAL, shader=lit)
    mag.animate_position((.25, -1.2, .65), duration=.5, curve=curve.in_quad)
    mag.animate_rotation((120, 0, 60), duration=.5)
    destroy(mag, delay=.55)


def shoot():
    w = WEAPONS[s.weapon]
    s.mags[s.weapon] -= 1
    s.cooldown = w["delay"]
    muzzle.enabled = True
    invoke(setattr, muzzle, "enabled", False, delay=.05)
    s.kick = 1
    s.flash = .08
    SFX[w["name"]].play()
    s.shake = {"PLASMA": .012, "SCATTER": .06, "RAILGUN": .08, "MISSILE": .1}[w["name"]]
    muzzle.scale = random.uniform(.08, .16)
    casing = Entity(parent=camera, position=(.4, -.27, .75), model="cube",
                    scale=(.02, .02, .05), color=color.gold)
    casing.animate_position((.8, -.7, .6), duration=.4, curve=curve.in_quad)
    casing.animate_rotation((360, 200, 0), duration=.4)
    destroy(casing, delay=.45)

    for _ in range(w["pellets"]):
        r = w["spread"]
        aim = (camera.forward + Vec3(random.uniform(-r, r), random.uniform(-r, r),
                                     random.uniform(-r, r))).normalized()
        hit = raycast(camera.world_position, aim, distance=150, ignore=[player, *walls])
        tracer(muzzle.world_position,
               hit.world_point if hit.hit else camera.world_position + aim * 80)
        if not hit.hit:
            continue
        impact(hit)
        if w["blast"]:
            point = hit.world_point
            explode(point, color.orange)
            puff(point, color.yellow, w["blast"] * 1.5, .3)
            puff(point, color.dark_gray, w["blast"], 1)
            s.shake = .15
            for d in drones[:]:
                if distance(d.position, point) < w["blast"]:
                    damage(d, w["damage"])
        elif hit.entity in drones:
            damage(hit.entity, w["damage"])


def hurt(amount):
    s.health -= amount
    s.combo = 0


def explode(pos, col):
    for _ in range(10):
        bit = Entity(model="cube", position=pos, scale=.2, color=col)
        offset = Vec3(random.uniform(-2, 2), random.uniform(-1, 2),
                      random.uniform(-2, 2))
        bit.animate_position(pos + offset, duration=.35)
        bit.animate_scale(0, duration=.35)
        destroy(bit, delay=.4)


def move_vertical():
    dt = min(time.dt, .05)
    s.vy -= GRAVITY * dt
    floor = raycast(player.position + Vec3(0, .5, 0), Vec3(0, -1, 0),
                    distance=.55 + max(0, -s.vy * dt), ignore=[player, *drones])
    if floor.hit and s.vy <= 0:
        player.y = floor.world_point.y
        s.vy = 0
        s.jumps = 0
    else:
        player.y += s.vy * dt
        s.jumps = max(s.jumps, 1)  # walking off a ledge leaves one air jump


def jump():
    if s.jumps < 2:
        s.vy = JUMP_SPEED
        s.jumps += 1
        if s.jumps == 2:
            puff(player.position, color.light_gray, 1.5, .3)


def update():
    if s.over:
        return

    move_vertical()
    player.x = clamp(player.x, -ARENA + 1, ARENA - 1)
    player.z = clamp(player.z, -ARENA + 1, ARENA - 1)
    s.cooldown -= time.dt
    moving = any(held_keys[k] for k in "wasd")
    bob = math.sin(time.time() * 10) * .015 if moving else 0
    s.kick = max(0, s.kick - time.dt * 6)
    w = WEAPONS[s.weapon]
    p = 0
    if s.reload > 0:
        p = max(.001, min(1, 1 - s.reload / w["reload"]))
    pose = animate_reload(p)
    left_hand.enabled = s.reload <= 0
    pump = 0
    if w["name"] == "SCATTER" and .1 < s.cooldown < .45:
        pump = math.sin((s.cooldown - .1) / .35 * math.pi)
    gun.z = .7 - s.kick * .16 - pump * .12
    gun.y = lerp(gun.y, -.3 + bob + pose * .08, min(1, time.dt * 15))
    gun.rotation_x = -s.kick * 12 - pose * 12

    s.shake = max(0, s.shake - time.dt * .5)
    camera.position = Vec3(random.uniform(-1, 1), random.uniform(-1, 1), 0) * s.shake
    if moving and player.y < .1:
        camera.y += abs(math.sin(time.time() * 10)) * .05
        s.step -= time.dt
        if s.step <= 0:
            SFX["step"].play()
            s.step = .22 if held_keys["shift"] else .33
    s.flash = max(0, s.flash - time.dt)
    tint = Vec3(1, .6, .2) * s.flash * 40
    scene.set_shader_input("flash_col", tint)
    scene.set_shader_input("flash_pos", muzzle.world_position)
    scene.set_shader_input("eye", camera.world_position)
    s.marker_time -= time.dt
    if s.marker_time <= 0:
        marker.enabled = False

    if s.reload > 0:
        s.reload -= time.dt
        if s.reload <= 0:
            s.mags[s.weapon] = WEAPONS[s.weapon]["mag"]
    elif held_keys["left mouse"] and s.cooldown <= 0 and mouse.locked:
        if s.mags[s.weapon] > 0:
            shoot()
        else:
            start_reload()

    s.combo_time -= time.dt
    if s.combo_time <= 0:
        s.combo = 0

    if s.message_time is not None:
        s.message_time -= time.dt
        if s.message_time <= 0:
            message.text = ""
            s.message_time = None

    for d in drones[:]:
        if d.flash > 0:
            d.flash -= time.dt
            if d.flash <= 0:
                d.body.clear_color_scale()

        target = player.position + Vec3(0, 1.5, 0)
        d.look_at(target)
        for hub in d.rotors:
            hub.rotation_y += 1500 * time.dt
        d.body.y = math.sin(time.time() * 5 + d.x) * .06
        direction = (target - d.position).normalized()
        gap = distance(d.position, target)
        skip = [player, *drones]

        if d.kind == "gunner":
            d.fire_timer -= time.dt
            if d.fire_timer <= 0 and gap < 30:
                d.fire_timer = 2
                b = Entity(model="sphere", scale=.35, color=color.cyan,
                           position=d.position)
                b.direction, b.life = direction, 4
                bullets.append(b)

        if d.kind != "gunner" or gap > 16:
            flat = Vec3(direction.x, 0, direction.z).normalized()
            if raycast(d.position, flat, distance=d.scale_x + 1, ignore=skip).hit:
                d.y += 5 * time.dt
            else:
                move = direction * d.speed * time.dt
                below = raycast(d.position, Vec3(0, -1, 0),
                                distance=d.scale_y, ignore=skip)
                if below.hit:
                    move.y = max(0, move.y)
                d.position += move

        if gap < .8 + d.scale_x / 2:
            explode(d.world_position, color.orange)
            hurt(d.hit_damage)
            drones.remove(d)
            destroy(d)

    for b in bullets[:]:
        step = 14 * time.dt
        b.life -= time.dt
        wall = raycast(b.position, b.direction, distance=step + .2,
                       ignore=[player, *drones, *walls])
        b.position += b.direction * step
        struck = distance(b.position, player.position + Vec3(0, 1.3, 0)) < 1
        if struck:
            hurt(10)
        if struck or wall.hit or b.life <= 0:
            bullets.remove(b)
            destroy(b)

    if s.health <= 0:
        s.health = 0
        game_over()
    elif not drones:
        s.health = min(100, s.health + 20)
        spawn_wave()

    w = WEAPONS[s.weapon]
    ammo = "RELOADING..." if s.reload > 0 else f"{s.mags[s.weapon]}/{w['mag']}"
    hud.text = (f"HEALTH: {s.health}\n{w['name']}: {ammo}\nSCORE: {s.score}\n"
                f"WAVE: {s.wave}   COMBO: x{s.combo}\nENEMIES: {len(drones)}")


def input(key):
    if key == "p":
        camera.shader = None if camera.shader else post
    if key == "space" and not s.over:
        jump()
    if key == "r" and not s.over:
        start_reload()
    elif key in ("1", "2", "3", "4") and not s.over:
        equip(int(key) - 1)
    elif key == "enter" and s.over:
        restart()
    elif key == "escape":
        mouse.locked = not mouse.locked


restart()
app.run()

