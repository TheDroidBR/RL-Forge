"""
UE3 UPK object injector for dynamic multi-layer vehicle Neon Underglow.

Injects one or more flat, horizontal, local-space additive `ParticleSystem`
layers locked along Z (`EPAL_Z`, `PSA_Rectangle`) using Rocket League's
built-in unlit soft radial additive material `Car_FX.Materials.Glow_Mat`,
positioned via `ParticleModuleLocation` (with per-car automatic wheel/socket
height calculation), animated via `ParticleModuleColorScaleOverLife` lookup
curves with single-sprite `BurstList` loops, and driven natively by
`FXActorEvents` (`Spawned`, `Boost`, `SuperSonic`, `InAir`, `Team0`, `Team1`).
"""

from __future__ import annotations

import colorsys
import math
import struct
from dataclasses import dataclass

from core.ue3_loader import _parse_name_table
from core.upk import _parse_full_header

NEON_PRESETS: tuple[str, ...] = (
    "off",
    "cyber_combo",
    "rainbow",
    "boost_reactive",
    "solid",
    "pulse",
    "dual_fade",
    "police",
    "fire_ice",
    "team_sync",
)

_REQUIRED_FNAMES = [
    # Import / class / material / event names
    "Core",
    "Class",
    "Package",
    "Engine",
    "ProjectX",
    "FXActorEvent_X",
    "FXActorEvents",
    "Spawned",
    "Boost",
    "SuperSonic",
    "InAir",
    "Team0",
    "Team1",
    "Material",
    "Car_FX",
    "Materials",
    "Glow_Mat",
    "ParticleModuleOrientationAxisLock",
    "ParticleModuleLocation",
    "ParticleModuleColorScaleOverLife",
    "ParticleSystem",
    "ParticleSpriteEmitter",
    "ParticleLODLevel",
    "ParticleModuleRequired",
    "ParticleModuleSpawn",
    "ParticleModuleLifetime",
    "ParticleModuleSize",
    "ParticleModuleColor",
    "ParticleSystemComponent",
    # Property / enum / struct names
    "None",
    "BoolProperty",
    "FloatProperty",
    "IntProperty",
    "ByteProperty",
    "NameProperty",
    "ObjectProperty",
    "ArrayProperty",
    "StructProperty",
    "LODMethod",
    "ParticleSystemLODMethod",
    "PARTICLESYSTEMLODMETHOD_DirectSet",
    "UpdateTime_Delta",
    "Emitters",
    "bRegenerateLODDuplicate",
    "bShouldResetPeakCounts",
    "LODDistances",
    "FixedRelativeBoundingBox",
    "Box",
    "bUseFixedRelativeBoundingBox",
    "Delay",
    "DelayLow",
    "EmitterName",
    "LODLevels",
    "RequiredModule",
    "Modules",
    "SpawnModule",
    "PeakActiveParticles",
    "ScreenAlignment",
    "EParticleScreenAlignment",
    "PSA_Rectangle",
    "bUseLocalSpace",
    "bKillOnDeactivate",
    "bKillOnCompleted",
    "bUseLegacyEmitterTime",
    "EmitterLoops",
    "EmitterDuration",
    "SpawnRate",
    "RawDistributionFloat",
    "RawDistributionVector",
    "Distribution",
    "LookupTable",
    "LookupTableTimeScale",
    "LODValidity",
    "Rate",
    "RateScale",
    "BurstList",
    "Count",
    "CountLow",
    "Time",
    "LifeTime",
    "StartSize",
    "StartColor",
    "StartAlpha",
    "ColorScaleOverLife",
    "AlphaScaleOverLife",
    "StartLocation",
    "LockAxisFlags",
    "EParticleAxisLock",
    "EPAL_Z",
    "Template",
    "bIsCachedInPool",
    "ReplacementPrimitive",
    "Underglow",
    "NeonUnderglow",
    "NeonUnderglow_PS",
]


@dataclass
class NeonLayerSpec:
    name: str
    ps_name: str
    attach_events: list[str]
    detach_events: list[str]
    duration: float
    color_curve: list[tuple[float, float, float]]
    size_xy: tuple[float, float]
    alpha: float
    z_offset: float | None = None


def hex_to_hdr_rgb(
    hex_color: str | None,
    intensity: float = 6.2,
    default: tuple[float, float, float] = (0.0, 4.6, 6.4),
) -> tuple[float, float, float]:
    """Convert `#RRGGBB` to HDR RGB scaled for Rocket League's unlit additive Glow_Mat."""
    if not hex_color:
        return default
    h = hex_color.strip().lstrip("#")
    if len(h) != 6:
        return default
    try:
        r = int(h[0:2], 16) / 255.0
        g = int(h[2:4], 16) / 255.0
        b = int(h[4:6], 16) / 255.0
    except ValueError:
        return default
    if r == 0.0 and g == 0.0 and b == 0.0:
        return (0.02 * intensity, 0.02 * intensity, 0.02 * intensity)
    return (r * intensity, g * intensity, b * intensity)


def make_rainbow_curve(steps: int = 49, intensity: float = 6.8) -> list[tuple[float, float, float]]:
    """Generate a smooth closed 360-degree HSV rainbow HDR RGB curve."""
    if steps < 2:
        steps = 2
    out: list[tuple[float, float, float]] = []
    for i in range(steps):
        hue = (i / (steps - 1)) % 1.0
        r, g, b = colorsys.hsv_to_rgb(hue, 1.0, 1.0)
        out.append((r * intensity, g * intensity, b * intensity))
    out[-1] = out[0]
    return out


def make_gradient_loop(
    stops: list[tuple[float, float, float]],
    steps: int = 41,
) -> list[tuple[float, float, float]]:
    """Generate a smooth cosine-interpolated closed loop through RGB stops."""
    if len(stops) < 2 or steps < 2:
        return list(stops) if stops else [(0.0, 4.6, 6.4)]
    segs = len(stops) - 1
    out: list[tuple[float, float, float]] = []
    for i in range(steps):
        u = (i / (steps - 1)) * segs
        s = min(int(u), segs - 1)
        t = u - s
        w = 0.5 - 0.5 * math.cos(math.pi * t)
        c0 = stops[s]
        c1 = stops[s + 1]
        out.append((
            c0[0] + (c1[0] - c0[0]) * w,
            c0[1] + (c1[1] - c0[1]) * w,
            c0[2] + (c1[2] - c0[2]) * w,
        ))
    out[-1] = out[0]
    return out


def make_pulse_curve(
    rgb: tuple[float, float, float],
    steps: int = 33,
    min_scale: float = 0.22,
    max_scale: float = 1.15,
) -> list[tuple[float, float, float]]:
    """Generate a smooth breathing intensity loop for a single HDR RGB color."""
    out: list[tuple[float, float, float]] = []
    for i in range(max(2, steps)):
        phase = (i / (steps - 1)) * 2.0 * math.pi
        s = min_scale + (max_scale - min_scale) * (0.5 - 0.5 * math.cos(phase))
        out.append((rgb[0] * s, rgb[1] * s, rgb[2] * s))
    out[-1] = out[0]
    return out


def make_police_curve(steps: int = 25) -> list[tuple[float, float, float]]:
    """Generate an alternating Neon Red <-> Electric Blue double-strobe curve."""
    red = (7.2, 0.05, 0.1)
    blue = (0.1, 0.5, 7.6)
    dim = (0.04, 0.04, 0.08)
    pattern = [red, red, dim, red, dim, dim, blue, blue, dim, blue, dim, dim]
    out: list[tuple[float, float, float]] = []
    n = len(pattern)
    for i in range(max(2, steps)):
        idx = min(int((i / (steps - 1)) * n), n - 1)
        out.append(pattern[idx])
    out[-1] = out[0]
    return out


def build_combo_insano_layers(z_offset: float | None = None) -> list[NeonLayerSpec]:
    """
    3-stage reactive dynamic underglow preset:
      1. Base (driving): smooth Cyan <-> Deep Blue <-> Cyber Violet loop (5.0s)
      2. Boost (holding boost): Cyan -> Magenta -> Red-Orange -> Gold surge (2.4s)
      3. SuperSonic (overdrive): fast full 360-degree RGB rainbow loop (1.8s)
    All three detach automatically while airborne (`InAir`).
    """
    return [
        NeonLayerSpec(
            name="NeonUnderglow_Base",
            ps_name="NeonUnderglow_Base_PS",
            attach_events=["Spawned"],
            detach_events=["InAir", "Boost", "SuperSonic"],
            duration=5.0,
            color_curve=make_gradient_loop(
                [(0.0, 4.6, 6.4), (0.3, 1.8, 6.8), (2.8, 0.5, 6.4), (0.0, 4.6, 6.4)],
                steps=41,
            ),
            size_xy=(245.0, 175.0),
            alpha=0.72,
            z_offset=z_offset,
        ),
        NeonLayerSpec(
            name="NeonUnderglow_Boost",
            ps_name="NeonUnderglow_Boost_PS",
            attach_events=["Boost"],
            detach_events=["InAir", "SuperSonic"],
            duration=2.4,
            color_curve=make_gradient_loop(
                [
                    (0.0, 4.6, 6.4),
                    (6.4, 0.2, 5.2),
                    (7.2, 1.2, 0.1),
                    (6.8, 3.6, 0.0),
                    (6.4, 0.2, 5.2),
                    (0.0, 4.6, 6.4),
                ],
                steps=41,
            ),
            size_xy=(270.0, 195.0),
            alpha=0.78,
            z_offset=z_offset,
        ),
        NeonLayerSpec(
            name="NeonUnderglow_SuperSonic",
            ps_name="NeonUnderglow_SuperSonic_PS",
            attach_events=["SuperSonic"],
            detach_events=["InAir"],
            duration=1.8,
            color_curve=make_rainbow_curve(steps=49, intensity=6.8),
            size_xy=(290.0, 210.0),
            alpha=0.82,
            z_offset=z_offset,
        ),
    ]


def build_preset_layers(
    preset: str,
    hex_color: str | None = None,
    hex_color_2: str | None = None,
    z_offset: float | None = None,
) -> list[NeonLayerSpec]:
    """Build the list of NeonLayerSpec entries for any supported preset name."""
    p = (preset or "cyber_combo").strip().lower()
    if p == "combo":
        p = "cyber_combo"

    c1 = hex_to_hdr_rgb(hex_color, intensity=6.2, default=(0.0, 4.6, 6.4))
    c2 = hex_to_hdr_rgb(hex_color_2, intensity=6.6, default=(6.4, 0.2, 5.2))

    if p == "cyber_combo":
        return build_combo_insano_layers(z_offset=z_offset)

    if p == "rainbow":
        return [
            NeonLayerSpec(
                name="NeonUnderglow",
                ps_name="NeonUnderglow_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=4.5,
                color_curve=make_rainbow_curve(steps=49, intensity=6.2),
                size_xy=(250.0, 180.0),
                alpha=0.75,
                z_offset=z_offset,
            )
        ]

    if p == "solid":
        return [
            NeonLayerSpec(
                name="NeonUnderglow",
                ps_name="NeonUnderglow_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=1.0,
                color_curve=[c1],
                size_xy=(245.0, 175.0),
                alpha=0.72,
                z_offset=z_offset,
            )
        ]

    if p == "pulse":
        return [
            NeonLayerSpec(
                name="NeonUnderglow",
                ps_name="NeonUnderglow_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=2.8,
                color_curve=make_pulse_curve(c1, steps=33, min_scale=0.22, max_scale=1.15),
                size_xy=(248.0, 178.0),
                alpha=0.75,
                z_offset=z_offset,
            )
        ]

    if p == "dual_fade":
        return [
            NeonLayerSpec(
                name="NeonUnderglow",
                ps_name="NeonUnderglow_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=4.0,
                color_curve=make_gradient_loop([c1, c2, c1], steps=41),
                size_xy=(248.0, 178.0),
                alpha=0.74,
                z_offset=z_offset,
            )
        ]

    if p == "boost_reactive":
        c1_hi = (c1[0] * 1.2, c1[1] * 1.2, c1[2] * 1.2)
        c2_hi = (c2[0] * 1.2, c2[1] * 1.2, c2[2] * 1.2)
        return [
            NeonLayerSpec(
                name="NeonUnderglow_Base",
                ps_name="NeonUnderglow_Base_PS",
                attach_events=["Spawned"],
                detach_events=["InAir", "Boost", "SuperSonic"],
                duration=3.6,
                color_curve=make_pulse_curve(c1, steps=25, min_scale=0.65, max_scale=1.08),
                size_xy=(245.0, 175.0),
                alpha=0.72,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_Boost",
                ps_name="NeonUnderglow_Boost_PS",
                attach_events=["Boost"],
                detach_events=["InAir", "SuperSonic"],
                duration=2.2,
                color_curve=make_gradient_loop([c1, c2, c2_hi, c2, c1], steps=33),
                size_xy=(270.0, 195.0),
                alpha=0.78,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_SuperSonic",
                ps_name="NeonUnderglow_SuperSonic_PS",
                attach_events=["SuperSonic"],
                detach_events=["InAir"],
                duration=1.2,
                color_curve=make_gradient_loop([c2_hi, c1_hi, c2_hi], steps=29),
                size_xy=(288.0, 208.0),
                alpha=0.82,
                z_offset=z_offset,
            ),
        ]

    if p == "police":
        return [
            NeonLayerSpec(
                name="NeonUnderglow_Police",
                ps_name="NeonUnderglow_Police_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=0.9,
                color_curve=make_police_curve(steps=25),
                size_xy=(255.0, 182.0),
                alpha=0.80,
                z_offset=z_offset,
            )
        ]

    if p == "fire_ice":
        return [
            NeonLayerSpec(
                name="NeonUnderglow_Ice",
                ps_name="NeonUnderglow_Ice_PS",
                attach_events=["Spawned"],
                detach_events=["InAir", "Boost", "SuperSonic"],
                duration=4.0,
                color_curve=make_gradient_loop(
                    [(0.0, 4.8, 6.8), (2.2, 5.2, 7.0), (0.0, 4.8, 6.8)],
                    steps=33,
                ),
                size_xy=(245.0, 175.0),
                alpha=0.73,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_Fire",
                ps_name="NeonUnderglow_Fire_PS",
                attach_events=["Boost"],
                detach_events=["InAir", "SuperSonic"],
                duration=2.0,
                color_curve=make_gradient_loop(
                    [(0.0, 4.8, 6.8), (7.4, 0.6, 0.0), (7.2, 2.4, 0.0), (7.4, 0.6, 0.0)],
                    steps=33,
                ),
                size_xy=(272.0, 196.0),
                alpha=0.80,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_Inferno",
                ps_name="NeonUnderglow_Inferno_PS",
                attach_events=["SuperSonic"],
                detach_events=["InAir"],
                duration=1.4,
                color_curve=make_gradient_loop(
                    [(7.6, 4.2, 0.1), (7.6, 0.5, 0.0), (7.6, 4.2, 0.1)],
                    steps=29,
                ),
                size_xy=(290.0, 210.0),
                alpha=0.84,
                z_offset=z_offset,
            ),
        ]

    if p == "team_sync":
        return [
            NeonLayerSpec(
                name="NeonUnderglow_Team0",
                ps_name="NeonUnderglow_Team0_PS",
                attach_events=["Team0"],
                detach_events=["InAir", "Boost", "SuperSonic"],
                duration=4.0,
                color_curve=make_gradient_loop(
                    [(0.0, 3.0, 7.0), (0.0, 5.0, 6.6), (0.0, 3.0, 7.0)],
                    steps=33,
                ),
                size_xy=(245.0, 175.0),
                alpha=0.74,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_Team1",
                ps_name="NeonUnderglow_Team1_PS",
                attach_events=["Team1"],
                detach_events=["InAir", "Boost", "SuperSonic"],
                duration=4.0,
                color_curve=make_gradient_loop(
                    [(7.0, 2.2, 0.0), (7.0, 4.2, 0.2), (7.0, 2.2, 0.0)],
                    steps=33,
                ),
                size_xy=(245.0, 175.0),
                alpha=0.74,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_Boost",
                ps_name="NeonUnderglow_Boost_PS",
                attach_events=["Boost"],
                detach_events=["InAir", "SuperSonic"],
                duration=1.8,
                color_curve=make_gradient_loop(
                    [(4.0, 5.8, 7.4), (7.2, 6.6, 5.0), (4.0, 5.8, 7.4)],
                    steps=29,
                ),
                size_xy=(270.0, 195.0),
                alpha=0.80,
                z_offset=z_offset,
            ),
            NeonLayerSpec(
                name="NeonUnderglow_SuperSonic",
                ps_name="NeonUnderglow_SuperSonic_PS",
                attach_events=["SuperSonic"],
                detach_events=["InAir"],
                duration=1.6,
                color_curve=make_rainbow_curve(steps=41, intensity=6.8),
                size_xy=(290.0, 210.0),
                alpha=0.83,
                z_offset=z_offset,
            ),
        ]

    raise ValueError(f"Unknown neon preset: {preset}")


def _encode_fname(name: str, flags: int = 0x0007000000000000) -> bytes:
    raw = name.encode("latin-1") + b"\x00"
    return struct.pack("<i", len(raw)) + raw + struct.pack("<Q", flags)


def _walk_ue3_props(
    blob: bytes | bytearray,
    names: list[str],
    pos: int,
) -> tuple[int, list[dict]]:
    """Walk consecutive UE3 FPropertyTags starting at `pos` until `None`."""
    n = len(names)
    props: list[dict] = []
    while pos + 8 <= len(blob):
        tag_start = pos
        ni, nn = struct.unpack_from("<ii", blob, pos)
        if not (0 <= ni < n):
            raise ValueError(f"Invalid FName index {ni}/{n} while walking properties at +{pos}")
        pname = names[ni]
        pos += 8
        if pname == "None":
            return pos, props

        if pos + 16 > len(blob):
            raise ValueError(f"Truncated property tag for {pname} at +{tag_start}")
        ti, _tn, sz, aidx = struct.unpack_from("<iiii", blob, pos)
        size_off = pos + 8
        if not (0 <= ti < n):
            raise ValueError(f"Invalid property type index {ti}/{n} for {pname} at +{pos}")
        tname = names[ti]
        pos += 16

        extra = ""
        if tname in ("StructProperty", "ByteProperty"):
            if pos + 8 > len(blob):
                raise ValueError(f"Truncated extra FName for {pname} ({tname}) at +{pos}")
            si, _sn = struct.unpack_from("<ii", blob, pos)
            extra = names[si] if 0 <= si < n else f"?{si}"
            pos += 8
        elif tname == "BoolProperty":
            if pos + 1 > len(blob):
                raise ValueError(f"Truncated BoolProperty value for {pname} at +{pos}")
            props.append({
                "name": pname,
                "name_num": nn,
                "type": tname,
                "extra": "",
                "size": 0,
                "size_off": size_off,
                "val_off": pos,
                "val_end": pos + 1,
                "array_idx": aidx,
            })
            pos += 1
            continue

        val_off = pos
        val_end = pos + sz
        if sz < 0 or val_end > len(blob):
            raise ValueError(f"Property {pname} ({tname}) out of bounds: {val_off}+{sz} > {len(blob)}")
        props.append({
            "name": pname,
            "name_num": nn,
            "type": tname,
            "extra": extra,
            "size": sz,
            "size_off": size_off,
            "val_off": val_off,
            "val_end": val_end,
            "array_idx": aidx,
        })
        pos = val_end

    raise ValueError("Reached end of property blob without encountering 'None'")


def _auto_compute_z_offset(
    data: bytes,
    names: list[str],
    exports: list[tuple[int, ...]],
    imp_name_fn,
    shift: int,
) -> float:
    """
    Compute the ideal local-space Z offset below the `Underglow` socket so the
    flat glow sits right above the floor across all vehicle skeletons.
    Matches the empirically tuned Fennec sweet spot (`-8.90`).
    """
    ug_z = 0.0
    found_ug = False
    fl_z: float | None = None
    front_r: float | None = None

    for ex in exports:
        cls_idx, _sup, _out, _obj_idx, _num, _arch, _fl, _fh, ser_sz, ser_off = ex
        if ser_sz <= 0 or cls_idx >= 0:
            continue
        cls = imp_name_fn(cls_idx)
        blob = data[ser_off + shift : ser_off + shift + ser_sz]
        if cls == "SkeletalMeshSocket" and not found_ug:
            try:
                _, pr = _walk_ue3_props(blob, names, 4)
                pm = {p["name"]: p for p in pr}
                sn_p = pm.get("SocketName")
                if sn_p and names[struct.unpack_from("<i", blob, sn_p["val_off"])[0]].lower() == "underglow":
                    found_ug = True
                    rl_p = pm.get("RelativeLocation")
                    if rl_p and rl_p["size"] == 12:
                        ug_z = struct.unpack_from("<fff", blob, rl_p["val_off"])[2]
            except Exception:
                pass
        elif cls == "ProductAsset_Body_TA" and front_r is None:
            try:
                _, pr = _walk_ue3_props(blob, names, 4)
                fa = next((p for p in pr if p["name"] == "FrontAxle"), None)
                if fa:
                    _, sub = _walk_ue3_props(blob, names, fa["val_off"])
                    wr = next((p for p in sub if p["name"] == "WheelMeshRadius" and p["type"] == "FloatProperty"), None)
                    if wr:
                        front_r = struct.unpack_from("<f", blob, wr["val_off"])[0]
            except Exception:
                pass
        elif cls == "SkeletalMesh" and fl_z is None:
            for bn in ("fl_wheeltranslation_jnt", "fl_wheel_jnt", "wheel_fl_jnt", "fl_suspension_jnt"):
                bi = next((idx for idx, nm in enumerate(names) if nm.lower() == bn), None)
                if bi is not None:
                    p = blob.find(struct.pack("<ii", bi, 0))
                    if p != -1 and p + 40 <= len(blob):
                        cand_z = struct.unpack_from("<3f", blob, p + 28)[2]
                        if -40.0 <= cand_z <= 20.0:
                            fl_z = cand_z
                            break

    eff_fl_z = fl_z if fl_z is not None else -6.2
    eff_r = front_r if (front_r is not None and 4.0 <= front_r <= 30.0) else 12.75
    auto_z = round((eff_fl_z - eff_r + 0.71) - ug_z, 2)
    return max(-22.0, min(2.0, auto_z))


class _PropWriter:
    """Minimal UE3 ver=868 property serializer."""

    def __init__(self, name_idx: dict[str, int]):
        self._ni = name_idx

    def fn(self, name: str, num: int = 0) -> bytes:
        return struct.pack("<ii", self._ni[name.lower()], num)

    def prop_bool(self, pname: str, val: bool) -> bytes:
        return self.fn(pname) + self.fn("BoolProperty") + struct.pack("<iiB", 0, 0, 1 if val else 0)

    def prop_int(self, pname: str, val: int) -> bytes:
        return self.fn(pname) + self.fn("IntProperty") + struct.pack("<iii", 4, 0, int(val))

    def prop_float(self, pname: str, val: float) -> bytes:
        return self.fn(pname) + self.fn("FloatProperty") + struct.pack("<iif", 4, 0, float(val))

    def prop_obj(self, pname: str, obj_idx: int) -> bytes:
        return self.fn(pname) + self.fn("ObjectProperty") + struct.pack("<iii", 4, 0, int(obj_idx))

    def prop_name(self, pname: str, val: str, num: int = 0) -> bytes:
        return self.fn(pname) + self.fn("NameProperty") + struct.pack("<ii", 8, 0) + self.fn(val, num)

    def prop_enum(self, pname: str, enum_name: str, enum_val: str) -> bytes:
        return (
            self.fn(pname)
            + self.fn("ByteProperty")
            + struct.pack("<ii", 8, 0)
            + self.fn(enum_name)
            + self.fn(enum_val)
        )

    def prop_byte(self, pname: str, val: int) -> bytes:
        return (
            self.fn(pname)
            + self.fn("ByteProperty")
            + struct.pack("<ii", 1, 0)
            + self.fn("None")
            + struct.pack("<B", int(val) & 0xFF)
        )

    def prop_array(self, pname: str, payload: bytes) -> bytes:
        return self.fn(pname) + self.fn("ArrayProperty") + struct.pack("<ii", len(payload), 0) + payload

    def prop_struct(self, pname: str, sname: str, payload: bytes) -> bytes:
        return (
            self.fn(pname)
            + self.fn("StructProperty")
            + struct.pack("<ii", len(payload), 0)
            + self.fn(sname)
            + payload
        )

    def raw_dist_float(self, pname: str, val: float | None) -> bytes:
        body = bytearray(self.prop_obj("Distribution", 0))
        if val is not None:
            fv = float(val)
            body.extend(self.prop_array("LookupTable", struct.pack("<i4f", 4, fv, fv, fv, fv)))
        body.extend(self.fn("None"))
        return self.prop_struct(pname, "RawDistributionFloat", bytes(body))

    def raw_dist_vector(self, pname: str, x: float, y: float, z: float) -> bytes:
        fx, fy, fz = float(x), float(y), float(z)
        lo = min(fx, fy, fz)
        hi = max(fx, fy, fz)
        body = bytearray(self.prop_obj("Distribution", 0))
        body.extend(self.prop_array("LookupTable", struct.pack("<i8f", 8, lo, hi, fx, fy, fz, fx, fy, fz)))
        body.extend(self.fn("None"))
        return self.prop_struct(pname, "RawDistributionVector", bytes(body))

    def raw_dist_vector_curve(self, pname: str, keyframes: list[tuple[float, float, float]]) -> bytes:
        if len(keyframes) <= 1:
            r, g, b = keyframes[0] if keyframes else (1.0, 1.0, 1.0)
            return self.raw_dist_vector(pname, r, g, b)
        flat: list[float] = []
        lo = float("inf")
        hi = float("-inf")
        for r, g, b in keyframes:
            fr, fg, fb = float(r), float(g), float(b)
            flat.extend((fr, fg, fb))
            lo = min(lo, fr, fg, fb)
            hi = max(hi, fr, fg, fb)
        values = [lo, hi] + flat
        table = struct.pack(f"<i{len(values)}f", len(values), *values)
        body = bytearray(self.prop_obj("Distribution", 0))
        body.extend(self.prop_array("LookupTable", table))
        body.extend(self.prop_float("LookupTableTimeScale", float(len(keyframes) - 1)))
        body.extend(self.fn("None"))
        return self.prop_struct(pname, "RawDistributionVector", bytes(body))

    def burst_list_single(self, count: int = 1, count_low: int = -1, time: float = 0.0) -> bytes:
        elem = (
            self.prop_int("Count", count)
            + self.prop_int("CountLow", count_low)
            + self.prop_float("Time", time)
            + self.fn("None")
        )
        return self.prop_array("BurstList", struct.pack("<i", 1) + elem)


def _pack_export(
    cls_idx: int,
    outer_idx: int,
    obj_name_idx: int,
    obj_name_num: int,
    flags_lo: int,
    flags_hi: int,
    ser_sz: int,
    ser_off: int,
) -> bytes:
    return struct.pack(
        "<iiiiiiIIii8i",
        cls_idx,
        0,
        outer_idx,
        obj_name_idx,
        obj_name_num,
        0,
        flags_lo,
        flags_hi,
        ser_sz,
        ser_off,
        0,
        1,
        0,
        0,
        0,
        0,
        0,
        0,
    )


def inject_neon_underglow_layers(
    data: bytes,
    chunk_metas: list[tuple[int, int]],
    chunk_offsets_uncomp: list[int],
    layers: list[NeonLayerSpec],
) -> tuple[bytes, list[tuple[int, int]], list[int]]:
    """
    Inject one or more dynamic `NeonLayerSpec` additive particle systems into a
    decrypted SeekFree vehicle UPK and bind them to the `Underglow` socket via
    `FXActor_TA.Attachments`.

    Returns (updated_decrypted_bytes, new_chunk_metas, new_chunk_offsets_uncomp).
    """
    if not layers:
        raise ValueError("At least one NeonLayerSpec is required.")
    if not chunk_metas or len(chunk_metas) != len(chunk_offsets_uncomp):
        raise ValueError("Invalid chunk metadata provided to inject_neon_underglow_layers.")

    # 1. Parse header & tables
    hdr = _parse_full_header(data)
    total_hdr = struct.unpack_from("<i", data, 8)[0]
    folder_len = struct.unpack_from("<i", data, 12)[0]
    pos = 16 + (folder_len if folder_len > 0 else -folder_len * 2) + 4
    name_cnt, name_off, exp_cnt, exp_off, imp_cnt, imp_off, dep_off = struct.unpack_from("<iiiiiii", data, pos)

    gen_cnt_off = pos + 28 + 16 + 16  # pos + 60
    gen_cnt = struct.unpack_from("<i", data, gen_cnt_off)[0]
    if gen_cnt < 1 or gen_cnt > 1000:
        raise ValueError(f"Unexpected GenerationCount: {gen_cnt}")
    last_gen_off = gen_cnt_off + 4 + (gen_cnt - 1) * 12
    gen_exp_cnt, gen_name_cnt = struct.unpack_from("<ii", data, last_gen_off)
    if gen_exp_cnt != exp_cnt or gen_name_cnt != name_cnt:
        raise ValueError(
            f"Generations[-1] mismatch: ({gen_exp_cnt}, {gen_name_cnt}) != ({exp_cnt}, {name_cnt})"
        )

    names, ok = _parse_name_table(data, name_off, name_cnt, 8)
    if not ok or len(names) != name_cnt:
        raise ValueError(f"Failed to parse NameTable: {len(names)}/{name_cnt}")

    cur = name_off
    for _ in range(name_cnt):
        slen = struct.unpack_from("<i", data, cur)[0]
        alen = slen if slen > 0 else -slen * 2
        cur += 4 + alen + 8
    if cur != imp_off:
        raise ValueError(f"NameTable end {cur} != ImportOffset {imp_off}")
    if imp_off + imp_cnt * 28 != exp_off:
        raise ValueError(f"ImportTable end {imp_off + imp_cnt * 28} != ExportOffset {exp_off}")
    if exp_off + exp_cnt * 72 != dep_off:
        raise ValueError(f"ExportTable end {exp_off + exp_cnt * 72} != DependsOffset {dep_off}")

    name_idx: dict[str, int] = {nm.lower(): i for i, nm in enumerate(names)}

    imports: list[tuple[int, int, int, int, int, int, int]] = [
        struct.unpack_from("<iiiiiii", data, imp_off + i * 28) for i in range(imp_cnt)
    ]

    def imp_name(neg_idx: int) -> str:
        if neg_idx < 0 and -neg_idx <= imp_cnt:
            return names[imports[-neg_idx - 1][5]]
        return ""

    exports: list[tuple[int, ...]] = [
        struct.unpack_from("<iiiiiiIIii", data, exp_off + i * 72) for i in range(exp_cnt)
    ]

    shift = total_hdr - dep_off

    # Compute per-car auto Z offset once if any layer requests auto height
    auto_z: float | None = None
    if any(layer.z_offset is None for layer in layers):
        auto_z = _auto_compute_z_offset(data, names, exports, imp_name, shift)

    # Locate target FXActor_TA export named "FXActor" (fallback: any FXActor_TA with usable attachment)
    fx_candidates: list[int] = []
    for i, ex in enumerate(exports):
        cls_idx, _sup, _out, obj_idx, _obj_num, _arch, _fl, _fh, ser_sz, _ser_off = ex
        if ser_sz <= 0:
            continue
        if imp_name(cls_idx).lower() == "fxactor_ta":
            if names[obj_idx].lower() == "fxactor":
                fx_candidates.insert(0, i + 1)
            else:
                fx_candidates.append(i + 1)

    if not fx_candidates:
        raise ValueError("No non-empty FXActor_TA export found in package.")

    selected_fx_exp_idx: int | None = None
    selected_fx_info: dict | None = None
    fallback_fx: tuple[int, dict] | None = None

    for cand_idx in fx_candidates:
        ex = exports[cand_idx - 1]
        fx_ser_sz, fx_ser_off = ex[8], ex[9]
        fx_blob = data[fx_ser_off + shift : fx_ser_off + shift + fx_ser_sz]
        try:
            _end_pos, top_props = _walk_ue3_props(fx_blob, names, 4)
        except ValueError:
            continue
        att_prop = next((p for p in top_props if p["name"] == "Attachments" and p["type"] == "ArrayProperty"), None)
        if not att_prop:
            continue
        arr_cnt_off = att_prop["val_off"]
        arr_cnt = struct.unpack_from("<i", fx_blob, arr_cnt_off)[0]
        elem_cur = arr_cnt_off + 4
        spawned_elem = None
        first_usable_elem = None
        for _ in range(arr_cnt):
            elem_start = elem_cur
            elem_cur, eprops = _walk_ue3_props(fx_blob, names, elem_cur)
            p_name = next((p for p in eprops if p["name"] == "Name" and p["type"] == "NameProperty"), None)
            p_sock = next((p for p in eprops if p["name"] == "SocketOrBoneName" and p["type"] == "NameProperty"), None)
            p_comp = next((p for p in eprops if p["name"] == "Component" and p["type"] == "ObjectProperty"), None)
            p_any = next((p for p in eprops if p["name"] == "AttachAny" and p["type"] == "ArrayProperty"), None)
            p_detach = next((p for p in eprops if p["name"] == "DetachAny" and p["type"] == "ArrayProperty"), None)
            if p_name and p_sock and p_comp and p_any and p_detach:
                elem_tuple = (elem_start, elem_cur, p_name, p_sock, p_comp, p_detach, eprops)
                if first_usable_elem is None:
                    first_usable_elem = elem_tuple
                a_cnt = struct.unpack_from("<i", fx_blob, p_any["val_off"])[0]
                if a_cnt > 0 and p_any["size"] == 4 + a_cnt * 4:
                    objs = struct.unpack_from(f"<{a_cnt}i", fx_blob, p_any["val_off"] + 4)
                    if any(imp_name(o).lower() == "spawned" for o in objs):
                        spawned_elem = elem_tuple
                        break

        if spawned_elem is not None:
            selected_fx_exp_idx = cand_idx
            selected_fx_info = {
                "arr_size_off": att_prop["size_off"],
                "arr_size": att_prop["size"],
                "arr_cnt_off": arr_cnt_off,
                "arr_cnt": arr_cnt,
                "attachments_end": att_prop["val_end"],
                "template_elem": spawned_elem,
            }
            break
        elif first_usable_elem is not None and fallback_fx is None:
            fallback_fx = (
                cand_idx,
                {
                    "arr_size_off": att_prop["size_off"],
                    "arr_size": att_prop["size"],
                    "arr_cnt_off": arr_cnt_off,
                    "arr_cnt": arr_cnt,
                    "attachments_end": att_prop["val_end"],
                    "template_elem": first_usable_elem,
                },
            )

    if selected_fx_exp_idx is None and fallback_fx is not None:
        selected_fx_exp_idx, selected_fx_info = fallback_fx

    if selected_fx_exp_idx is None or selected_fx_info is None:
        raise ValueError("Could not find an FXActor_TA export with a usable FXComponentAttachment template.")

    # 2. Append missing FNames to NameTable (including dynamic layer/event names)
    req_names = list(_REQUIRED_FNAMES)
    for layer in layers:
        req_names.extend([layer.name, layer.ps_name])
        req_names.extend(layer.attach_events)
        req_names.extend(layer.detach_events)

    appended_names = bytearray()
    d_names = 0
    for req in req_names:
        key = req.lower()
        if key not in name_idx:
            new_i = name_cnt + d_names
            appended_names.extend(_encode_fname(req))
            name_idx[key] = new_i
            d_names += 1
    d_name_bytes = len(appended_names)

    # 3. Resolve or append required Imports
    all_imports = list(imports)
    appended_imports = bytearray()
    d_imp_cnt = 0

    def ensure_import(cp_name: str, cn_name: str, outer: int, obj_name: str) -> int:
        nonlocal d_imp_cnt
        cp_i = name_idx[cp_name.lower()]
        cn_i = name_idx[cn_name.lower()]
        obj_i = name_idx[obj_name.lower()]
        for i, (cp, _cpn, cn, _cnn, out, oi, _oin) in enumerate(all_imports):
            if cp == cp_i and cn == cn_i and out == outer and oi == obj_i:
                return -(i + 1)
        rec = (cp_i, 0, cn_i, 0, outer, obj_i, 0)
        all_imports.append(rec)
        appended_imports.extend(struct.pack("<iiiiiii", *rec))
        d_imp_cnt += 1
        return -len(all_imports)

    imp_engine = ensure_import("Core", "Package", 0, "Engine")
    imp_fx_events = ensure_import("Core", "Package", 0, "FXActorEvents")
    event_imp_map: dict[str, int] = {}
    for layer in layers:
        for ev in layer.attach_events + layer.detach_events:
            ev_l = ev.lower()
            if ev_l not in event_imp_map:
                event_imp_map[ev_l] = ensure_import("ProjectX", "FXActorEvent_X", imp_fx_events, ev)

    imp_car_fx = ensure_import("Core", "Package", 0, "Car_FX")
    imp_cfx_mats = ensure_import("Core", "Package", imp_car_fx, "Materials")
    imp_glow_mat = ensure_import("Engine", "Material", imp_cfx_mats, "Glow_Mat")

    cls_ps = ensure_import("Core", "Class", imp_engine, "ParticleSystem")
    cls_emit = ensure_import("Core", "Class", imp_engine, "ParticleSpriteEmitter")
    cls_lod = ensure_import("Core", "Class", imp_engine, "ParticleLODLevel")
    cls_req = ensure_import("Core", "Class", imp_engine, "ParticleModuleRequired")
    cls_spawn = ensure_import("Core", "Class", imp_engine, "ParticleModuleSpawn")
    cls_life = ensure_import("Core", "Class", imp_engine, "ParticleModuleLifetime")
    cls_size = ensure_import("Core", "Class", imp_engine, "ParticleModuleSize")
    cls_col = ensure_import("Core", "Class", imp_engine, "ParticleModuleColor")
    cls_col_scale = ensure_import("Core", "Class", imp_engine, "ParticleModuleColorScaleOverLife")
    cls_lock = ensure_import("Core", "Class", imp_engine, "ParticleModuleOrientationAxisLock")
    cls_loc = ensure_import("Core", "Class", imp_engine, "ParticleModuleLocation")
    cls_psc = ensure_import("Core", "Class", imp_engine, "ParticleSystemComponent")

    d_imp_bytes = len(appended_imports)

    # 4. Build 12 new Exports per layer + cloned FXComponentAttachments
    fx_ex = exports[selected_fx_exp_idx - 1]
    pkg_outer = fx_ex[2]
    fx_ser_sz, fx_ser_off = fx_ex[8], fx_ex[9]
    fx_file_off = fx_ser_off + shift
    fx_blob_mut = bytearray(data[fx_file_off : fx_file_off + fx_ser_sz])

    sel_start, sel_end, p_name, p_sock, p_comp, p_detach, tpl_props = selected_fx_info["template_elem"]
    p_any = next(p for p in tpl_props if p["name"] == "AttachAny" and p["type"] == "ArrayProperty")
    if not (p_any["val_off"] < p_detach["val_off"]):
        raise ValueError("Expected AttachAny before DetachAny inside cloned FXComponentAttachment.")

    zero_float_props = [
        p for p in tpl_props
        if p["name"] in ("AttachDelay", "DetachDelay", "LifeTime") and p["type"] == "FloatProperty" and p["size"] == 4
    ]
    zero_bool_props = [
        p for p in tpl_props
        if p["name"] == "bExistingAttachment" and p["type"] == "BoolProperty"
    ]

    w = _PropWriter(name_idx)
    p4 = b"\xff\xff\xff\xff"
    p8 = b"\x00\x00\x00\x00\xff\xff\xff\xff"

    new_exp_specs: list[tuple[int, int, str, int, int, int, bytes]] = []
    all_new_atts = bytearray()

    for idx_l, layer in enumerate(layers):
        base = exp_cnt + len(new_exp_specs)
        e_ps = base + 1
        e_emit = base + 2
        e_lod = base + 3
        e_req = base + 4
        e_spawn = base + 5
        e_life = base + 6
        e_size = base + 7
        e_col = base + 8
        e_col_scale = base + 9
        e_lock = base + 10
        e_loc = base + 11
        e_psc = base + 12
        sub_num = 90 + idx_l

        dur = float(layer.duration)
        bw = max(layer.size_xy[0], layer.size_xy[1], 240.0)
        eff_z = float(layer.z_offset if layer.z_offset is not None else (auto_z if auto_z is not None else -8.90))

        blob_ps = b"".join([
            p4,
            w.prop_enum("LODMethod", "ParticleSystemLODMethod", "PARTICLESYSTEMLODMETHOD_DirectSet"),
            w.prop_float("UpdateTime_Delta", 0.016667),
            w.prop_array("Emitters", struct.pack("<ii", 1, e_emit)),
            w.prop_bool("bRegenerateLODDuplicate", True),
            w.prop_bool("bShouldResetPeakCounts", True),
            w.prop_array("LODDistances", struct.pack("<if", 1, 0.0)),
            w.prop_struct("FixedRelativeBoundingBox", "Box", struct.pack("<ffffffB", -bw, -bw, -80.0, bw, bw, 80.0, 1)),
            w.prop_bool("bUseFixedRelativeBoundingBox", True),
            w.prop_float("Delay", 0.0),
            w.prop_float("DelayLow", 0.0),
            w.fn("None"),
        ])

        blob_emit = b"".join([
            p4,
            w.prop_name("EmitterName", layer.name, 0),
            w.prop_array("LODLevels", struct.pack("<ii", 1, e_lod)),
            w.fn("None"),
        ])

        blob_lod = b"".join([
            p4,
            w.prop_obj("RequiredModule", e_req),
            w.prop_array("Modules", struct.pack("<7i", 6, e_life, e_size, e_col, e_col_scale, e_lock, e_loc)),
            w.prop_obj("SpawnModule", e_spawn),
            w.prop_int("PeakActiveParticles", 2),
            w.fn("None"),
        ])

        blob_req = b"".join([
            p4,
            w.prop_obj("Material", imp_glow_mat),
            w.prop_enum("ScreenAlignment", "EParticleScreenAlignment", "PSA_Rectangle"),
            w.prop_bool("bUseLocalSpace", True),
            w.prop_bool("bKillOnDeactivate", True),
            w.prop_bool("bKillOnCompleted", False),
            w.prop_bool("bUseLegacyEmitterTime", False),
            w.prop_int("EmitterLoops", 0),
            w.prop_float("EmitterDuration", dur),
            w.raw_dist_float("SpawnRate", None),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_spawn = b"".join([
            p4,
            w.raw_dist_float("Rate", 0.0),
            w.raw_dist_float("RateScale", 1.0),
            w.burst_list_single(1, -1, 0.0),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_life = b"".join([
            p4,
            w.raw_dist_float("LifeTime", dur),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_size = b"".join([
            p4,
            w.raw_dist_vector("StartSize", layer.size_xy[0], layer.size_xy[1], 1.0),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_col = b"".join([
            p4,
            w.raw_dist_vector("StartColor", 1.0, 1.0, 1.0),
            w.raw_dist_float("StartAlpha", layer.alpha),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_col_scale = b"".join([
            p4,
            w.raw_dist_vector_curve("ColorScaleOverLife", layer.color_curve),
            w.raw_dist_float("AlphaScaleOverLife", 1.0),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_lock = b"".join([
            p4,
            w.prop_enum("LockAxisFlags", "EParticleAxisLock", "EPAL_Z"),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_loc = b"".join([
            p4,
            w.raw_dist_vector("StartLocation", 0.0, 0.0, eff_z),
            w.prop_byte("LODValidity", 0x01),
            w.fn("None"),
        ])

        blob_psc = b"".join([
            p8,
            w.prop_obj("Template", e_ps),
            w.prop_bool("bIsCachedInPool", False),
            w.prop_obj("ReplacementPrimitive", 0),
            w.fn("None"),
        ])

        new_exp_specs.extend([
            (cls_ps, pkg_outer, layer.ps_name, 0, 0x0, 0x000F0005, blob_ps),
            (cls_emit, e_ps, "ParticleSpriteEmitter", sub_num, 0x0, 0x00070001, blob_emit),
            (cls_lod, e_emit, "ParticleLODLevel", sub_num, 0x0, 0x00070001, blob_lod),
            (cls_req, e_ps, "ParticleModuleRequired", sub_num, 0x0, 0x00070001, blob_req),
            (cls_spawn, e_ps, "ParticleModuleSpawn", sub_num, 0x0, 0x00070001, blob_spawn),
            (cls_life, e_ps, "ParticleModuleLifetime", sub_num, 0x0, 0x00070001, blob_life),
            (cls_size, e_ps, "ParticleModuleSize", sub_num, 0x0, 0x00070001, blob_size),
            (cls_col, e_ps, "ParticleModuleColor", sub_num, 0x0, 0x00070001, blob_col),
            (cls_col_scale, e_ps, "ParticleModuleColorScaleOverLife", sub_num, 0x0, 0x00070001, blob_col_scale),
            (cls_lock, e_ps, "ParticleModuleOrientationAxisLock", sub_num, 0x0, 0x00070001, blob_lock),
            (cls_loc, e_ps, "ParticleModuleLocation", sub_num, 0x0, 0x00070001, blob_loc),
            (cls_psc, selected_fx_exp_idx, "ParticleSystemComponent", sub_num, 0x02000400, 0x00070005, blob_psc),
        ])

        # Clone template attachment: patch fixed-size fields first, then DetachAny (higher offset), then AttachAny
        new_att = bytearray(fx_blob_mut[sel_start:sel_end])
        struct.pack_into("<ii", new_att, p_name["val_off"] - sel_start, name_idx[layer.name.lower()], 0)
        struct.pack_into("<ii", new_att, p_sock["val_off"] - sel_start, name_idx["underglow"], 0)
        struct.pack_into("<i", new_att, p_comp["val_off"] - sel_start, e_psc)
        for zp in zero_float_props:
            struct.pack_into("<f", new_att, zp["val_off"] - sel_start, 0.0)
        for zb in zero_bool_props:
            new_att[zb["val_off"] - sel_start] = 0

        det_imps = [event_imp_map[ev.lower()] for ev in layer.detach_events]
        det_payload = struct.pack(f"<i{len(det_imps)}i", len(det_imps), *det_imps)
        struct.pack_into("<i", new_att, p_detach["size_off"] - sel_start, len(det_payload))
        new_att[p_detach["val_off"] - sel_start : p_detach["val_end"] - sel_start] = det_payload

        att_imps = [event_imp_map[ev.lower()] for ev in layer.attach_events]
        att_payload = struct.pack(f"<i{len(att_imps)}i", len(att_imps), *att_imps)
        struct.pack_into("<i", new_att, p_any["size_off"] - sel_start, len(att_payload))
        new_att[p_any["val_off"] - sel_start : p_any["val_end"] - sel_start] = att_payload

        all_new_atts.extend(new_att)

    d_exp_cnt = len(new_exp_specs)
    fx_delta = len(all_new_atts)
    struct.pack_into("<i", fx_blob_mut, selected_fx_info["arr_size_off"], selected_fx_info["arr_size"] + fx_delta)
    struct.pack_into("<i", fx_blob_mut, selected_fx_info["arr_cnt_off"], selected_fx_info["arr_cnt"] + len(layers))
    att_end = selected_fx_info["attachments_end"]
    fx_blob_mut[att_end:att_end] = all_new_atts

    # 5. Update header, ExportTable, chunk metadata, and reassemble
    hdr_delta = d_name_bytes + d_imp_bytes + d_exp_cnt * 72

    fx_chunk_i: int | None = None
    for i, (u_off, u_sz) in enumerate(chunk_metas):
        if u_off <= fx_ser_off < u_off + u_sz:
            fx_chunk_i = i
            break
    if fx_chunk_i is None:
        raise ValueError(f"Could not find SeekFree chunk containing FXActor SerialOffset={fx_ser_off}")

    updated_exports = bytearray(data[exp_off : exp_off + exp_cnt * 72])
    for i in range(exp_cnt):
        rec_off = i * 72
        ser_sz = struct.unpack_from("<i", updated_exports, rec_off + 32)[0]
        ser_off = struct.unpack_from("<i", updated_exports, rec_off + 36)[0]
        if i == selected_fx_exp_idx - 1:
            struct.pack_into("<ii", updated_exports, rec_off + 32, ser_sz + fx_delta, ser_off + hdr_delta)
        elif ser_sz > 0:
            if ser_off < fx_ser_off:
                struct.pack_into("<i", updated_exports, rec_off + 36, ser_off + hdr_delta)
            else:
                struct.pack_into("<i", updated_exports, rec_off + 36, ser_off + hdr_delta + fx_delta)

    old_u_end = chunk_metas[-1][0] + chunk_metas[-1][1]
    appended_exp_records = bytearray()
    appended_exp_blobs = bytearray()
    for cls_i, out_i, nm_s, nm_num, fl_lo, fl_hi, blob in new_exp_specs:
        ser_off = old_u_end + hdr_delta + fx_delta + len(appended_exp_blobs)
        appended_exp_records.extend(
            _pack_export(cls_i, out_i, name_idx[nm_s.lower()], nm_num, fl_lo, fl_hi, len(blob), ser_off)
        )
        appended_exp_blobs.extend(blob)

    summary = bytearray(data[:name_off])
    struct.pack_into("<i", summary, 8, total_hdr + hdr_delta)
    struct.pack_into("<i", summary, pos + 0, name_cnt + d_names)
    struct.pack_into("<i", summary, pos + 8, exp_cnt + d_exp_cnt)
    struct.pack_into("<i", summary, pos + 12, exp_off + d_name_bytes + d_imp_bytes)
    struct.pack_into("<i", summary, pos + 16, imp_cnt + d_imp_cnt)
    struct.pack_into("<i", summary, pos + 20, imp_off + d_name_bytes)
    struct.pack_into("<i", summary, pos + 24, dep_off + hdr_delta)

    for extra_off in (4, 8, 12, 16):
        val = struct.unpack_from("<i", summary, hdr["depends_offset_off"] + extra_off)[0]
        if val >= dep_off:
            struct.pack_into("<i", summary, hdr["depends_offset_off"] + extra_off, val + hdr_delta)

    struct.pack_into("<ii", summary, last_gen_off, exp_cnt + d_exp_cnt, name_cnt + d_names)
    rel_chunk_off = struct.unpack_from("<i", summary, hdr["chunk_info_off_off"])[0]
    struct.pack_into("<i", summary, hdr["chunk_info_off_off"], rel_chunk_off + hdr_delta)

    chunk_table_and_garbage = data[dep_off:total_hdr]

    out_bytes = bytearray()
    out_bytes.extend(summary)
    out_bytes.extend(data[name_off:imp_off])
    out_bytes.extend(appended_names)
    out_bytes.extend(data[imp_off:exp_off])
    out_bytes.extend(appended_imports)
    out_bytes.extend(updated_exports)
    out_bytes.extend(appended_exp_records)
    out_bytes.extend(chunk_table_and_garbage)
    out_bytes.extend(data[total_hdr:fx_file_off])
    out_bytes.extend(fx_blob_mut)
    out_bytes.extend(data[fx_file_off + fx_ser_sz :])
    out_bytes.extend(appended_exp_blobs)

    new_chunk_metas: list[tuple[int, int]] = []
    new_chunk_offsets_uncomp: list[int] = []
    num_chunks = len(chunk_metas)
    total_appended_sz = len(appended_exp_blobs)
    for i in range(num_chunks):
        u_off, u_sz = chunk_metas[i]
        f_off = chunk_offsets_uncomp[i]
        if i < fx_chunk_i:
            n_u_off = u_off + hdr_delta
            n_f_off = f_off + hdr_delta
            n_u_sz = u_sz
        elif i == fx_chunk_i:
            n_u_off = u_off + hdr_delta
            n_f_off = f_off + hdr_delta
            n_u_sz = u_sz + fx_delta
        else:
            n_u_off = u_off + hdr_delta + fx_delta
            n_f_off = f_off + hdr_delta + fx_delta
            n_u_sz = u_sz
        if i == num_chunks - 1:
            n_u_sz += total_appended_sz
        new_chunk_metas.append((n_u_off, n_u_sz))
        new_chunk_offsets_uncomp.append(n_f_off)

    return bytes(out_bytes), new_chunk_metas, new_chunk_offsets_uncomp


def inject_neon_underglow(
    data: bytes,
    chunk_metas: list[tuple[int, int]],
    chunk_offsets_uncomp: list[int],
    rgb: tuple[float, float, float] = (0.0, 4.6, 6.4),
    size_xy: tuple[float, float] = (245.0, 175.0),
    alpha: float = 0.72,
    z_offset: float | None = None,
    preset: str = "cyber_combo",
    hex_color: str | None = None,
    hex_color_2: str | None = None,
) -> tuple[bytes, list[tuple[int, int]], list[int]]:
    """High-level entry point supporting all NEON_PRESETS with optional per-car auto Z."""
    preset_l = (preset or "cyber_combo").strip().lower()
    if preset_l == "solid" and hex_color is None and rgb != (0.0, 4.6, 6.4):
        layers = [
            NeonLayerSpec(
                name="NeonUnderglow",
                ps_name="NeonUnderglow_PS",
                attach_events=["Spawned"],
                detach_events=["InAir"],
                duration=1.0,
                color_curve=[rgb],
                size_xy=size_xy,
                alpha=alpha,
                z_offset=z_offset,
            )
        ]
    else:
        layers = build_preset_layers(
            preset=preset_l,
            hex_color=hex_color,
            hex_color_2=hex_color_2,
            z_offset=z_offset,
        )
    return inject_neon_underglow_layers(data, chunk_metas, chunk_offsets_uncomp, layers)
