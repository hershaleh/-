bl_info = {
    "name": "TTF Glyph Editor",
    "author": "Claude",
    "version": (2, 2, 0),
    "blender": (3, 6, 0),
    "location": "3D Viewport > N Panel > TTF Editor",
    "description": "Import glyphs from a TrueType (.ttf) font (static or variable, at any weight) as editable Bezier curves, edit them, save back to a .ttf",
    "category": "Import-Export",
}

import array
import math
import os
import subprocess
import sys

import bpy
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty)
from mathutils import Vector


# ----------------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------------

def fonttools_ok():
    try:
        import fontTools  # noqa: F401
        return True
    except ImportError:
        return False


def modules_dir():
    path = bpy.utils.user_resource('SCRIPTS', path="modules", create=True)
    if path not in sys.path:
        sys.path.append(path)
    return path


def glyph_objects(font_path=None, location=None):
    for o in bpy.data.objects:
        if o.type == 'CURVE' and "ttf_glyph_name" in o:
            if font_path is not None and o.get("ttf_font_path") != font_path:
                continue
            if location is not None and o.get("ttf_location", "") != location:
                continue
            yield o


# ---- variable fonts --------------------------------------------------------

_axes_cache = {}


def font_axes(path):
    """[(tag, min, default, max), ...] for a variable font, [] for a static one."""
    try:
        key = (path, os.path.getmtime(path))
    except OSError:
        return []
    if key not in _axes_cache:
        axes = []
        try:
            from fontTools.ttLib import TTFont
            f = TTFont(path, lazy=True, fontNumber=0)
            if 'fvar' in f:
                axes = [(a.axisTag, a.minValue, a.defaultValue, a.maxValue)
                        for a in f['fvar'].axes]
            f.close()
        except Exception:
            axes = []
        _axes_cache[key] = axes
    return _axes_cache[key]


def build_location(axes, weight, extra):
    """Full axis location: every axis is pinned (default unless set), so the
    result is a static font. 'extra' is text like 'wdth=87 opsz=14'."""
    loc = {tag: df for tag, lo, df, hi in axes}
    if 'wght' in loc:
        loc['wght'] = weight
    for part in extra.replace(",", " ").replace(";", " ").split():
        if "=" in part:
            tag, _, val = part.partition("=")
            try:
                if tag in loc:
                    loc[tag] = float(val)
            except ValueError:
                pass
    for tag, lo, df, hi in axes:
        loc[tag] = max(lo, min(hi, loc[tag]))
    return loc


def loc_to_str(loc):
    return ";".join(f"{t}={v:g}" for t, v in sorted(loc.items()))


def str_to_loc(text):
    loc = {}
    for part in text.split(";"):
        tag, _, val = part.partition("=")
        if tag and val:
            loc[tag] = float(val)
    return loc


def instantiate(font, loc):
    """Turn a variable TTFont into a static one at the given location."""
    from fontTools.varLib import instancer
    return instancer.instantiateVariableFont(font, loc, inplace=True)


# ---- TrueType contour  ->  list of line / quadratic segments ---------------

def contour_segments(pts):
    """pts: list of (x, y, on_curve) of one TrueType contour.
    Returns a closed chain of segments:
        ('L', p0, None, p1)   straight line
        ('Q', p0, ctrl, p1)   quadratic bezier
    where every p is (x, y)."""
    if len(pts) == 0:
        return []
    first_on = next((i for i, p in enumerate(pts) if p[2]), None)
    if first_on is None:
        a, b = pts[-1], pts[0]
        start = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, True)
        seq = [start] + list(pts) + [start]
    else:
        rot = list(pts[first_on:]) + list(pts[:first_on])
        seq = rot + [rot[0]]

    segs = []
    cur = seq[0]
    i = 1
    while i < len(seq):
        p = seq[i]
        if p[2]:
            if (p[0], p[1]) != (cur[0], cur[1]):
                segs.append(('L', (cur[0], cur[1]), None, (p[0], p[1])))
            cur = p
            i += 1
            continue
        nxt = seq[i + 1] if i + 1 < len(seq) else seq[0]
        if nxt[2]:
            end = nxt
            i += 2
        else:
            end = ((p[0] + nxt[0]) / 2, (p[1] + nxt[1]) / 2, True)
            i += 1
        segs.append(('Q', (cur[0], cur[1]), (p[0], p[1]), (end[0], end[1])))
        cur = end
    return segs


# ---- cubic bezier  ->  quadratic bezier(s) ---------------------------------

def _cubic_pt(p0, c1, c2, p3, t):
    mt = 1 - t
    a, b, c, d = mt * mt * mt, 3 * mt * mt * t, 3 * mt * t * t, t * t * t
    return (a * p0[0] + b * c1[0] + c * c2[0] + d * p3[0],
            a * p0[1] + b * c1[1] + c * c2[1] + d * p3[1])


def _quad_pt(p0, q, p2, t):
    mt = 1 - t
    a, b, c = mt * mt, 2 * mt * t, t * t
    return (a * p0[0] + b * q[0] + c * p2[0],
            a * p0[1] + b * q[1] + c * p2[1])


def cubic_to_quads(p0, c1, c2, p3, tol, depth=0):
    """Approximate a cubic by quadratics. Returns [(ctrl, end), ...]."""
    q = ((3 * (c1[0] + c2[0]) - p0[0] - p3[0]) / 4,
         (3 * (c1[1] + c2[1]) - p0[1] - p3[1]) / 4)
    err = 0.0
    for s in range(1, 8):
        t = s / 8
        a = _cubic_pt(p0, c1, c2, p3, t)
        b = _quad_pt(p0, q, p3, t)
        err = max(err, math.hypot(a[0] - b[0], a[1] - b[1]))
    if err <= tol or depth >= 6:
        return [(q, p3)]

    def mid(a, b):
        return ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    m01, m12, m23 = mid(p0, c1), mid(c1, c2), mid(c2, p3)
    m012, m123 = mid(m01, m12), mid(m12, m23)
    m = mid(m012, m123)
    return (cubic_to_quads(p0, m01, m012, m, tol, depth + 1) +
            cubic_to_quads(m, m123, m23, p3, tol, depth + 1))


def is_straight(p0, c1, c2, p3, tol):
    dx, dy = p3[0] - p0[0], p3[1] - p0[1]
    ln = math.hypot(dx, dy)
    if ln < 1e-9:
        return (math.hypot(c1[0] - p0[0], c1[1] - p0[1]) <= tol and
                math.hypot(c2[0] - p0[0], c2[1] - p0[1]) <= tol)
    for c in (c1, c2):
        d = abs((c[0] - p0[0]) * dy - (c[1] - p0[1]) * dx) / ln
        if d > tol:
            return False
    return True


# ---- polygon helpers (for fixing contour direction) -----------------------

def signed_area(poly):
    a = 0.0
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        a += x1 * y2 - x2 * y1
    return a / 2


def point_in_poly(pt, poly):
    x, y = pt
    inside = False
    j = len(poly) - 1
    for i in range(len(poly)):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if (yi > y) != (yj > y) and x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi:
            inside = not inside
        j = i
    return inside


# ---- Blender spline  ->  TrueType contour ---------------------------------

def spline_to_contour(spline, mat, inv, tol):
    """Returns (points [(x, y, on)], polygon [(x, y)]) in font units, or None."""
    bps = spline.bezier_points
    n = len(bps)
    if n < 2:
        return None

    def P(v):
        w = mat @ v
        return (w.x * inv, w.y * inv)

    cubics = []
    for i in range(n):
        a, b = bps[i], bps[(i + 1) % n]
        cubics.append((P(a.co), P(a.handle_right), P(b.handle_left), P(b.co)))

    poly = []
    for p0, c1, c2, p3 in cubics:
        for t in (0.0, 0.25, 0.5, 0.75):
            poly.append(_cubic_pt(p0, c1, c2, p3, t))

    pts = []
    for p0, c1, c2, p3 in cubics:
        pts.append((round(p0[0]), round(p0[1]), True))
        if is_straight(p0, c1, c2, p3, tol):
            continue
        subs = cubic_to_quads(p0, c1, c2, p3, tol)
        for j, (q, end) in enumerate(subs):
            pts.append((round(q[0]), round(q[1]), False))
            if j < len(subs) - 1:
                pts.append((round(end[0]), round(end[1]), True))

    # remove consecutive duplicates (also across the wrap-around)
    clean = []
    for p in pts:
        if not clean or clean[-1] != p:
            clean.append(p)
    while len(clean) > 1 and clean[0] == clean[-1]:
        clean.pop()

    # drop on-curve points that sit exactly between two off-curve points
    # (TrueType implies them, this keeps the glyph small like the original)
    m = len(clean)
    keep = []
    for i, p in enumerate(clean):
        if p[2] and m >= 3:
            a, b = clean[i - 1], clean[(i + 1) % m]
            if (not a[2]) and (not b[2]):
                mx, my = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2
                if abs(mx - p[0]) <= 0.5 and abs(my - p[1]) <= 0.5:
                    continue
        keep.append(p)
    if len(keep) < 3:
        return None
    return keep, poly


# ---- Hebrew marks: classification, anchors, GPOS (mark / mkmk), GDEF, metrics --
# Everything in this section is plain fontTools (no bpy) so it can be tested alone.

_MARK_BELOW = set(range(0x05B0, 0x05B9)) | {0x05BB, 0x05BD, 0x05C5, 0x05C7}
_MARK_ABOVE = {0x05B9, 0x05BA, 0x05BF, 0x05C4}
SHIN = 0x05E9


def mark_class(cp):
    """Anchor class a Hebrew mark attaches to: bottom / top / inside /
    top_right (shin dot) / top_left (sin dot), or None if cp is not a mark."""
    import unicodedata
    if cp == 0x05C1:
        return "top_right"
    if cp == 0x05C2:
        return "top_left"
    if cp == 0x05BC:
        return "inside"
    if cp in _MARK_BELOW:
        return "bottom"
    if cp in _MARK_ABOVE:
        return "top"
    if 0x0591 <= cp <= 0x05AF:                      # cantillation (te'amim)
        return "bottom" if unicodedata.combining(chr(cp)) in (218, 220, 222) else "top"
    return None


def is_hebrew_base(cp):
    return 0x05D0 <= cp <= 0x05EA


def auto_base_anchors(bbox, upem, cp):
    """Default anchors of a base letter, from its bounding box (font units)."""
    x0, y0, x1, y1 = bbox
    gap = round(upem * 0.03)
    w = x1 - x0
    cx = round((x0 + x1) / 2)
    a = {"bottom": (cx, y0 - gap),
         "top": (cx, y1 + gap),
         "inside": (cx, round((y0 + y1) / 2))}
    if cp == SHIN:
        a["top_right"] = (round(x0 + 0.80 * w), y1 + gap)
        a["top_left"] = (round(x0 + 0.22 * w), y1 + gap)
    return a


def auto_mark_anchor(bbox, cls):
    """Anchor on the mark itself: the point that is glued to the base anchor."""
    x0, y0, x1, y1 = bbox
    cx = round((x0 + x1) / 2)
    if cls == "bottom":
        return (cx, y1)                    # top edge of the mark touches the base
    if cls == "inside":
        return (cx, round((y0 + y1) / 2))  # centre of the dot in the letter
    return (cx, y0)                        # bottom edge of the mark touches the base


def _bbox(glyf, name):
    g = glyf[name]
    if g.numberOfContours == 0:
        return None
    g.recalcBounds(glyf)
    return (g.xMin, g.yMin, g.xMax, g.yMax)


def _get_or_make_gpos(font):
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables import otTables as ot
    if 'GPOS' in font:
        return font['GPOS'].table
    t = newTable('GPOS')
    g = ot.GPOS()
    g.Version = 0x00010000
    g.ScriptList = ot.ScriptList()
    g.ScriptList.ScriptRecord = []
    g.FeatureList = ot.FeatureList()
    g.FeatureList.FeatureRecord = []
    g.LookupList = ot.LookupList()
    g.LookupList.Lookup = []
    t.table = g
    font['GPOS'] = t
    return g


def _install_features(gpos, new_lookups):
    """new_lookups: {'mark': lookup, 'mkmk': lookup}. Hooks them into the 'hebr'
    script (created if absent, inheriting its features from DFLT/latn), replaces
    older mark/mkmk features there, and keeps feature/script lists sorted."""
    from fontTools.ttLib.tables import otTables as ot

    ll = gpos.LookupList.Lookup
    fl = gpos.FeatureList.FeatureRecord
    sl = gpos.ScriptList.ScriptRecord

    def new_feature(tag, lookup_index):
        fr = ot.FeatureRecord()
        fr.FeatureTag = tag
        fr.Feature = ot.Feature()
        fr.Feature.FeatureParams = None
        fr.Feature.LookupListIndex = [lookup_index]
        fr.Feature.LookupCount = 1
        fl.append(fr)
        return len(fl) - 1

    added = []
    for tag in ("mark", "mkmk"):
        if tag in new_lookups:
            ll.append(new_lookups[tag])
            added.append(new_feature(tag, len(ll) - 1))

    def is_markfeat(i):
        return fl[i].FeatureTag in ("mark", "mkmk")

    hebr = next((s for s in sl if s.ScriptTag == "hebr"), None)
    if hebr is None:
        src = next((s for s in sl if s.ScriptTag == "DFLT"), None) or \
              next((s for s in sl if s.ScriptTag == "latn"), None)
        hebr = ot.ScriptRecord()
        hebr.ScriptTag = "hebr"
        hebr.Script = ot.Script()
        ls = ot.LangSys()
        ls.LookupOrder = None
        ls.ReqFeatureIndex = 0xFFFF
        ls.FeatureIndex = list(src.Script.DefaultLangSys.FeatureIndex) if \
            (src is not None and src.Script.DefaultLangSys) else []
        hebr.Script.DefaultLangSys = ls
        hebr.Script.LangSysRecord = []
        sl.append(hebr)

    langsyses = [hebr.Script.DefaultLangSys] if hebr.Script.DefaultLangSys else []
    langsyses += [r.LangSys for r in hebr.Script.LangSysRecord]
    for ls in langsyses:
        ls.FeatureIndex = [i for i in ls.FeatureIndex if not is_markfeat(i)] + added
        ls.FeatureCount = len(ls.FeatureIndex)

    # sort features by tag (spec requirement) and remap every index
    order = sorted(range(len(fl)), key=lambda i: fl[i].FeatureTag)
    remap = {old: new for new, old in enumerate(order)}
    gpos.FeatureList.FeatureRecord = [fl[i] for i in order]
    gpos.FeatureList.FeatureCount = len(order)
    for s in sl:
        all_ls = ([s.Script.DefaultLangSys] if s.Script.DefaultLangSys else []) + \
                 [r.LangSys for r in s.Script.LangSysRecord]
        for ls in all_ls:
            ls.FeatureIndex = sorted(remap[i] for i in ls.FeatureIndex)
            ls.FeatureCount = len(ls.FeatureIndex)
            if ls.ReqFeatureIndex != 0xFFFF:
                ls.ReqFeatureIndex = remap[ls.ReqFeatureIndex]
    sl.sort(key=lambda s: s.ScriptTag)
    gpos.ScriptList.ScriptCount = len(sl)
    gpos.LookupList.LookupCount = len(ll)


def _set_gdef_classes(font, bases, marks):
    from fontTools.ttLib import newTable
    from fontTools.ttLib.tables import otTables as ot
    if 'GDEF' not in font:
        t = newTable('GDEF')
        g = ot.GDEF()
        g.Version = 0x00010000
        g.GlyphClassDef = None
        g.AttachList = None
        g.LigCaretList = None
        g.MarkAttachClassDef = None
        t.table = g
        font['GDEF'] = t
    g = font['GDEF'].table
    if g.GlyphClassDef is None:
        g.GlyphClassDef = ot.GlyphClassDef()
        g.GlyphClassDef.classDefs = {}
    cd = g.GlyphClassDef.classDefs
    for n in bases:
        cd.setdefault(n, 1)        # do not override ligature (2) set by the font
    for n in marks:
        cd[n] = 3


def fix_hebrew_marks(font, user_anchors=None, fix_metrics=True):
    """Build Mark-to-Base + Mark-to-Mark GPOS lookups for the Hebrew letters and
    points of 'font', set GDEF classes and (optionally) repair side bearings.

    user_anchors: {glyph_name: {anchor_class: (x, y)}} - hand placed anchors
    (font units) that override the automatic ones.
    Returns a short text report."""
    from fontTools.otlLib import builder as B
    user_anchors = user_anchors or {}
    glyf, hmtx = font['glyf'], font['hmtx']
    upem = font['head'].unitsPerEm
    gap = round(upem * 0.03)
    cmap = font.getBestCmap()
    gname_cp = {}
    for cp, nm in sorted(cmap.items(), reverse=True):
        gname_cp[nm] = cp                      # lowest code point wins

    marks, bases = {}, {}                      # name -> (cls, anchor) / name -> {cls: anchor}
    mkmk_marks, mkmk_bases = {}, {}
    for nm, cp in gname_cp.items():
        if nm not in glyf:
            continue
        bb = _bbox(glyf, nm)
        if bb is None:
            continue
        cls = mark_class(cp)
        if cls:
            anc = dict(user_anchors.get(nm, {}))
            a = anc.get(cls) or auto_mark_anchor(bb, cls)
            marks[nm] = (cls, a)
            if cls != "inside":                # stack marks of the same side
                grp = "mkb" if cls == "bottom" else "mkt"
                mkmk_marks[nm] = (grp, auto_mark_anchor(bb, cls))
                x0, y0, x1, y1 = bb
                cx = round((x0 + x1) / 2)
                mkmk_bases[nm] = {grp: (cx, y0 - gap) if cls == "bottom" else (cx, y1 + gap)}
        elif is_hebrew_base(cp):
            anc = auto_base_anchors(bb, upem, cp)
            anc.update(user_anchors.get(nm, {}))
            bases[nm] = anc

    if not marks or not bases:
        return "No Hebrew letters/points with outlines found - nothing to do."

    gmap = font.getReverseGlyphMap()
    A = lambda p: B.buildAnchor(int(round(p[0])), int(round(p[1])))
    cid = {c: i for i, c in enumerate(["bottom", "top", "inside", "top_right",
                                       "top_left", "mkb", "mkt"])}   # class ids
    sub_mb = B.buildMarkBasePosSubtable(
        {n: (cid[c], A(a)) for n, (c, a) in marks.items()},
        {n: {cid[c]: A(a) for c, a in d.items()} for n, d in bases.items()}, gmap)
    lookups = {"mark": B.buildLookup([sub_mb])}
    if mkmk_marks:
        from fontTools.ttLib.tables import otTables as ot
        mid = {"mkb": 0, "mkt": 1}
        mm = {n: (mid[c], A(a)) for n, (c, a) in mkmk_marks.items()}
        sub_mm = ot.MarkMarkPos()
        sub_mm.Format = 1
        sub_mm.ClassCount = 2
        sub_mm.Mark1Coverage = B.buildCoverage(mm, gmap)
        sub_mm.Mark2Coverage = B.buildCoverage(mkmk_bases, gmap)
        sub_mm.Mark1Array = B.buildMarkArray(mm, gmap)
        sub_mm.Mark2Array = ot.Mark2Array()
        sub_mm.Mark2Array.Mark2Count = len(sub_mm.Mark2Coverage.glyphs)
        sub_mm.Mark2Array.Mark2Record = [
            B.buildMark2Record([A(mkmk_bases[g][c]) if c in mkmk_bases[g] else None
                                for c in ("mkb", "mkt")])
            for g in sub_mm.Mark2Coverage.glyphs]
        lookups["mkmk"] = B.buildLookup([sub_mm])

    gpos = _get_or_make_gpos(font)
    _install_features(gpos, lookups)
    _set_gdef_classes(font, bases.keys(), marks.keys())

    notes = []
    if fix_metrics:
        for nm in marks:                       # combining marks take no space
            bb = _bbox(glyf, nm)
            hmtx[nm] = (0, bb[0])
        grown = 0
        for nm in bases:
            bb = _bbox(glyf, nm)
            adv, _ = hmtx[nm]
            need = bb[2] + round(upem * 0.03)  # ink must not reach the next letter
            if adv < need:
                adv = need
                grown += 1
            hmtx[nm] = (adv, bb[0])
        notes.append(f"{grown} letter advance(s) widened")
    return (f"GPOS mark+mkmk written: {len(marks)} marks, {len(bases)} letters"
            + ("; " + ", ".join(notes) if notes else ""))


# ----------------------------------------------------------------------------
# operators
# ----------------------------------------------------------------------------

class TTFE_OT_install_fonttools(bpy.types.Operator):
    bl_idname = "ttfe.install_fonttools"
    bl_label = "Install fontTools"
    bl_description = "Install the fontTools Python package into Blender's user modules folder"

    def execute(self, context):
        target = modules_dir()
        try:
            subprocess.check_call([sys.executable, "-m", "ensurepip", "--upgrade"])
        except Exception:
            pass
        try:
            subprocess.check_call([sys.executable, "-m", "pip", "install",
                                   "--upgrade", "--target", target, "fonttools"])
        except Exception as e:
            self.report({'ERROR'}, f"pip failed: {e}. Check your internet connection.")
            return {'CANCELLED'}
        import importlib
        importlib.invalidate_caches()
        if not fonttools_ok():
            self.report({'ERROR'}, "Installed, but import still fails. Restart Blender.")
            return {'CANCELLED'}
        self.report({'INFO'}, "fontTools installed.")
        return {'FINISHED'}


class TTFE_OT_import(bpy.types.Operator):
    bl_idname = "ttfe.import_glyphs"
    bl_label = "Import Glyphs"
    bl_description = "Create one editable Bezier curve object per character"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        if not fonttools_ok():
            self.report({'ERROR'}, "fontTools is not installed. Use the Install button.")
            return {'CANCELLED'}
        from fontTools.ttLib import TTFont

        sc = context.scene
        path = bpy.path.abspath(sc.ttfe_font_path)
        if not os.path.isfile(path):
            self.report({'ERROR'}, "Font file not found.")
            return {'CANCELLED'}
        try:
            font = TTFont(path, fontNumber=0)
        except Exception as e:
            self.report({'ERROR'}, f"Cannot read font: {e}")
            return {'CANCELLED'}
        if 'glyf' not in font:
            self.report({'ERROR'}, "Only TrueType outlines (glyf table) are supported, not CFF/OTF.")
            return {'CANCELLED'}
        loc_str = ""
        if 'fvar' in font:
            axes = [(a.axisTag, a.minValue, a.defaultValue, a.maxValue) for a in font['fvar'].axes]
            loc = build_location(axes, sc.ttfe_weight, sc.ttfe_axes)
            try:
                font = instantiate(font, loc)
            except Exception as e:
                self.report({'ERROR'}, f"Cannot instantiate variable font: {e}")
                return {'CANCELLED'}
            loc_str = loc_to_str(loc)

        upem = font['head'].unitsPerEm
        k = sc.ttfe_size / upem
        cmap = font.getBestCmap()
        hmtx = font['hmtx']
        glyf = font['glyf']
        hhea = font['hhea']
        line_h = (hhea.ascent - hhea.descent + hhea.lineGap) * k

        coll_name = "TTF_" + os.path.splitext(os.path.basename(path))[0]
        if loc_str:
            coll_name += "_" + loc_str.replace("=", "").replace(";", "_")
        coll = bpy.data.collections.get(coll_name)
        if coll is None:
            coll = bpy.data.collections.new(coll_name)
            sc.collection.children.link(coll)

        origin = sc.cursor.location.copy()
        missing = []
        created = []

        # ---- decide which glyphs to import and where to put them ----------
        items = []  # (glyph_name, char, x, y)
        if sc.ttfe_source == 'TEXT':
            cx = cy = 0.0
            for ch in sc.ttfe_text:
                if ch == "\n":
                    cx = 0.0
                    cy -= line_h
                    continue
                name = cmap.get(ord(ch))
                if name is None:
                    missing.append(ch)
                    continue
                items.append((name, ch, cx, cy))
                cx += hmtx[name][0] * k
        else:
            names = []
            chars = {}
            for cp, nm in sorted(cmap.items()):
                if nm not in chars:
                    chars[nm] = chr(cp)
                    names.append(nm)
            if sc.ttfe_source == 'ALL_GLYPHS':
                names = list(font.getGlyphOrder())
            names = [nm for nm in names if nm in glyf and glyf[nm].numberOfContours != 0]
            if names:
                max_adv = max(hmtx[nm][0] for nm in names if nm in hmtx.metrics)
                cell_w = min(max_adv, 2 * upem) * 1.1 * k
                cell_h = line_h * 1.1
                cols = max(1, sc.ttfe_cols)
                for idx, nm in enumerate(names):
                    items.append((nm, chars.get(nm, ""),
                                  (idx % cols) * cell_w, -(idx // cols) * cell_h))

        for name, ch, px, py in items:
            g = glyf[name]
            if g.numberOfContours != 0:
                coords, ends, flags = g.getCoordinates(glyf)
                cu = bpy.data.curves.new("Glyph_" + name, 'CURVE')
                cu.dimensions = '2D'
                cu.fill_mode = 'BOTH' if sc.ttfe_fill else 'NONE'
                cu.resolution_u = sc.ttfe_res

                s = 0
                for e in ends:
                    pts = [(coords[i][0], coords[i][1], bool(flags[i] & 1))
                           for i in range(s, e + 1)]
                    s = e + 1
                    segs = contour_segments(pts)
                    n = len(segs)
                    if n < 2:
                        continue

                    # every segment -> cubic control points (exact degree elevation)
                    right_h = [None] * n
                    left_h = [None] * n
                    for i, (kind, p0, q, p1) in enumerate(segs):
                        p0v = Vector((p0[0], p0[1]))
                        p1v = Vector((p1[0], p1[1]))
                        if kind == 'L':
                            c1 = p0v + (p1v - p0v) / 3
                            c2 = p1v + (p0v - p1v) / 3
                        else:
                            qv = Vector((q[0], q[1]))
                            c1 = p0v + (qv - p0v) * (2 / 3)
                            c2 = p1v + (qv - p1v) * (2 / 3)
                        right_h[i] = c1
                        left_h[(i + 1) % n] = c2

                    sp = cu.splines.new('BEZIER')
                    sp.use_cyclic_u = True
                    sp.bezier_points.add(n - 1)
                    for i, seg in enumerate(segs):
                        bp = sp.bezier_points[i]
                        p0 = seg[1]
                        bp.handle_left_type = 'FREE'
                        bp.handle_right_type = 'FREE'
                        bp.co = (p0[0] * k, p0[1] * k, 0.0)
                        bp.handle_left = (left_h[i].x * k, left_h[i].y * k, 0.0)
                        bp.handle_right = (right_h[i].x * k, right_h[i].y * k, 0.0)

                    # handle types: straight sides -> Vector, smooth joins -> Aligned
                    for i in range(n):
                        bp = sp.bezier_points[i]
                        left_line = segs[i - 1][0] == 'L'
                        right_line = segs[i][0] == 'L'
                        if left_line and right_line:
                            bp.handle_left_type = 'VECTOR'
                            bp.handle_right_type = 'VECTOR'
                        elif left_line:
                            bp.handle_left_type = 'VECTOR'
                        elif right_line:
                            bp.handle_right_type = 'VECTOR'
                        else:
                            v1 = bp.co - bp.handle_left
                            v2 = bp.handle_right - bp.co
                            l1, l2 = v1.length, v2.length
                            if l1 > 1e-9 and l2 > 1e-9:
                                cross = abs(v1.x * v2.y - v1.y * v2.x) / (l1 * l2)
                                if cross < 1e-3 and v1.dot(v2) > 0:
                                    bp.handle_left_type = 'ALIGNED'
                                    bp.handle_right_type = 'ALIGNED'

                obj = bpy.data.objects.new("Glyph_" + name, cu)
                coll.objects.link(obj)
                obj.location = (origin.x + px, origin.y + py, origin.z)
                obj["ttf_font_path"] = path
                obj["ttf_glyph_name"] = name
                obj["ttf_upem"] = upem
                obj["ttf_size"] = sc.ttfe_size
                obj["ttf_char"] = ch
                obj["ttf_location"] = loc_str
                created.append(obj)

        if not created:
            self.report({'WARNING'}, "No glyphs created (empty text or missing characters).")
            return {'CANCELLED'}

        for o in context.selected_objects:
            o.select_set(False)
        for o in created:
            o.select_set(True)
        context.view_layer.objects.active = created[0]

        msg = f"Imported {len(created)} glyph(s) as Bezier curves."
        if loc_str:
            msg += f" Variable font at {loc_str.replace(';', ', ')}."
        if missing:
            msg += " Missing in font: " + "".join(sorted(set(missing)))
        self.report({'INFO'}, msg)
        return {'FINISHED'}


class TTFE_OT_make_anchors(bpy.types.Operator):
    bl_idname = "ttfe.make_anchors"
    bl_label = "Create / Reset Anchors"
    bl_description = ("Create draggable anchor Empties (children of the glyph) on the selected "
                      "Hebrew letters and points. Letters get bottom/top/inside anchors "
                      "(shin: also the two dot anchors); each point gets the one anchor that "
                      "is glued to the letter's anchor of the same name. Move them, then Save")
    bl_options = {'REGISTER', 'UNDO'}

    @classmethod
    def poll(cls, context):
        return any("ttf_glyph_name" in o for o in context.selected_objects)

    def execute(self, context):
        made = skipped = 0
        for obj in [o for o in context.selected_objects if "ttf_glyph_name" in o]:
            ch = obj.get("ttf_char", "")
            cp = ord(ch) if ch else 0
            cls = mark_class(cp) if cp else None
            if not cls and not (cp and is_hebrew_base(cp)):
                skipped += 1
                continue
            xs, ys = [], []
            for sp in obj.data.splines:
                for bp in sp.bezier_points:
                    xs.append(bp.co.x)
                    ys.append(bp.co.y)
            if not xs:
                skipped += 1
                continue
            for c in [c for c in obj.children if "ttfe_anchor" in c]:
                bpy.data.objects.remove(c, do_unlink=True)
            k = obj["ttf_size"] / obj["ttf_upem"]          # font unit -> Blender unit
            inv = 1.0 / k
            bbox = (min(xs) * inv, min(ys) * inv, max(xs) * inv, max(ys) * inv)
            if cls:
                anchors = {cls: auto_mark_anchor(bbox, cls)}
            else:
                anchors = auto_base_anchors(bbox, obj["ttf_upem"], cp)
            for name, (x, y) in anchors.items():
                e = bpy.data.objects.new("A_%s.%s" % (name, obj["ttf_glyph_name"]), None)
                e.empty_display_type = 'PLAIN_AXES'
                e.empty_display_size = 0.03 * obj["ttf_size"]
                e["ttfe_anchor"] = name
                for coll in obj.users_collection:
                    coll.objects.link(e)
                e.parent = obj
                e.location = (x * k, y * k, 0.0)
                made += 1
        self.report({'INFO'}, f"Created {made} anchor(s); skipped {skipped} non-Hebrew glyph(s).")
        return {'FINISHED'} if made else {'CANCELLED'}


class TTFE_OT_edit(bpy.types.Operator):
    bl_idname = "ttfe.edit_selected"
    bl_label = "Edit Selected Glyphs"
    bl_description = "Enter Edit Mode on the selected glyph curves"

    @classmethod
    def poll(cls, context):
        return any("ttf_glyph_name" in o for o in context.selected_objects)

    def execute(self, context):
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        objs = [o for o in context.selected_objects if "ttf_glyph_name" in o]
        for o in context.selected_objects:
            if o not in objs:
                o.select_set(False)
        context.view_layer.objects.active = objs[0]
        bpy.ops.object.mode_set(mode='EDIT')
        return {'FINISHED'}


class TTFE_OT_toggle_fill(bpy.types.Operator):
    bl_idname = "ttfe.toggle_fill"
    bl_label = "Toggle Fill (selected)"
    bl_description = ("Show/hide the viewport fill of the selected glyphs. Blender fills overlapping "
                      "contours with an even-odd rule, so glyphs made of overlapping parts look "
                      "cut up when filled. The outline itself is always exact")

    @classmethod
    def poll(cls, context):
        return any("ttf_glyph_name" in o for o in context.selected_objects)

    def execute(self, context):
        objs = [o for o in context.selected_objects if "ttf_glyph_name" in o]
        new = 'NONE' if any(o.data.fill_mode != 'NONE' for o in objs) else 'BOTH'
        for o in objs:
            o.data.fill_mode = new
        return {'FINISHED'}


class TTFE_OT_save(bpy.types.Operator):
    bl_idname = "ttfe.save_font"
    bl_label = "Save Edited Font"
    bl_description = ("Write all glyph curves of the active glyph's font into a copy of "
                      "that .ttf (the original is never touched unless you choose its path)")

    @classmethod
    def poll(cls, context):
        return context.object is not None and "ttf_glyph_name" in context.object

    def execute(self, context):
        if not fonttools_ok():
            self.report({'ERROR'}, "fontTools is not installed.")
            return {'CANCELLED'}
        from fontTools.ttLib import TTFont
        from fontTools.ttLib.tables import ttProgram
        from fontTools.ttLib.tables._g_l_y_f import Glyph, GlyphCoordinates

        # make sure edit-mode changes are flushed to curve data
        if context.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        src = context.object["ttf_font_path"]
        loc_str = context.object.get("ttf_location", "")
        dst = bpy.path.abspath(context.scene.ttfe_save_path).strip()
        if not dst:
            root, ext = os.path.splitext(src)
            tag = ("_" + loc_str.replace("=", "").replace(";", "_")) if loc_str else ""
            dst = root + tag + "_edited" + ext
        if not dst.lower().endswith(".ttf"):
            dst += ".ttf"
        tol = context.scene.ttfe_tol

        try:
            font = TTFont(src, fontNumber=0)
            if 'fvar' in font:
                if not loc_str:
                    self.report({'ERROR'}, "This glyph was imported before variable-font "
                                           "support. Please import it again.")
                    return {'CANCELLED'}
                font = instantiate(font, str_to_loc(loc_str))
        except Exception as e:
            self.report({'ERROR'}, f"Cannot reopen source font: {e}")
            return {'CANCELLED'}
        glyf = font['glyf']
        hmtx = font['hmtx']

        count = 0
        for obj in glyph_objects(src, loc_str):
            name = obj["ttf_glyph_name"]
            inv = obj["ttf_upem"] / obj["ttf_size"]
            # use rotation/scale of the object, ignore where it was moved to
            mat = obj.matrix_basis.to_3x3()

            contours = []
            for sp in obj.data.splines:
                if sp.type != 'BEZIER':
                    self.report({'ERROR'}, f"'{obj.name}': only Bezier splines are supported "
                                           f"(found {sp.type}). Convert it with Set Spline Type > Bezier.")
                    return {'CANCELLED'}
                c = spline_to_contour(sp, mat, inv, tol)
                if c is not None:
                    contours.append(c)

            pts_list = [c[0] for c in contours]
            polys = [c[1] for c in contours]

            # Optional: fix winding (outer = clockwise, holes = counter-clockwise).
            # Off by default: glyphs with overlapping contours (accents, Hebrew,
            # Arabic, ...) would be wrongly flipped. Imported contours keep their
            # original direction, which is already correct.
            if context.scene.ttfe_fixdir:
                for i, poly in enumerate(polys):
                    depth = sum(1 for j, other in enumerate(polys)
                                if j != i and len(other) >= 3 and point_in_poly(poly[0], other))
                    clockwise = signed_area(poly) < 0
                    if (depth % 2 == 0) != clockwise:
                        pts_list[i] = pts_list[i][::-1]

            gl = Glyph()
            if pts_list:
                allpts, flags, ends = [], [], []
                for pts in pts_list:
                    allpts.extend((x, y) for x, y, _ in pts)
                    flags.extend(1 if o else 0 for _, _, o in pts)
                    ends.append(len(allpts) - 1)
                gl.numberOfContours = len(pts_list)
                gl.coordinates = GlyphCoordinates(allpts)
                gl.endPtsOfContours = ends
                gl.flags = array.array("B", flags)
                prog = ttProgram.Program()
                prog.fromBytecode(b"")
                gl.program = prog
                gl.recalcBounds(glyf)
                lsb = gl.xMin
            else:
                gl.numberOfContours = 0
                lsb = 0
            glyf[name] = gl
            hmtx[name] = (hmtx[name][0], lsb)
            count += 1

        if count == 0:
            self.report({'ERROR'}, "No glyph objects found for this font.")
            return {'CANCELLED'}
        mark_msg = ""
        sc = context.scene
        if sc.ttfe_fix_marks:
            user = {}
            for obj in glyph_objects(src, loc_str):
                mat = obj.matrix_basis.to_3x3()
                inv = obj["ttf_upem"] / obj["ttf_size"]
                for c in obj.children:
                    if "ttfe_anchor" in c:
                        v = mat @ c.location
                        user.setdefault(obj["ttf_glyph_name"], {})[c["ttfe_anchor"]] = \
                            (v.x * inv, v.y * inv)
            try:
                mark_msg = " " + fix_hebrew_marks(font, user, sc.ttfe_fix_metrics)
            except Exception as e:
                self.report({'ERROR'}, f"Mark positioning failed: {e}")
                return {'CANCELLED'}
        try:
            font.save(dst)
        except Exception as e:
            self.report({'ERROR'}, f"Save failed: {e}")
            return {'CANCELLED'}
        note = " (static font at " + loc_str.replace(";", ", ") + ")" if loc_str else ""
        self.report({'INFO'}, f"Saved {count} glyph(s) to {dst}{note}.{mark_msg}")
        return {'FINISHED'}


# ----------------------------------------------------------------------------
# panel
# ----------------------------------------------------------------------------

class TTFE_PT_main(bpy.types.Panel):
    bl_label = "TTF Glyph Editor"
    bl_idname = "TTFE_PT_main"
    bl_space_type = 'VIEW_3D'
    bl_region_type = 'UI'
    bl_category = "TTF Editor"

    def draw(self, context):
        sc = context.scene
        col = self.layout.column()

        if not fonttools_ok():
            box = col.box()
            box.label(text="fontTools is required", icon='ERROR')
            box.operator("ttfe.install_fonttools", icon='IMPORT')
            return

        box = col.box()
        box.label(text="1. Font", icon='FILE_FONT')
        box.prop(sc, "ttfe_font_path", text="")

        box = col.box()
        box.label(text="2. Import", icon='IMPORT')
        axes = font_axes(bpy.path.abspath(sc.ttfe_font_path))
        if axes:
            vb = box.box()
            vb.label(text="Variable font", icon='INFO')
            for tag, lo, df, hi in axes:
                vb.label(text=f"{tag}: {lo:g} - {hi:g}  (default {df:g})")
            if any(a[0] == 'wght' for a in axes):
                vb.prop(sc, "ttfe_weight")
            if any(a[0] != 'wght' for a in axes):
                vb.prop(sc, "ttfe_axes")
            vb.label(text="Saves as a static font at this setting")
        box.prop(sc, "ttfe_source", text="")
        if sc.ttfe_source == 'TEXT':
            box.prop(sc, "ttfe_text", text="Text")
        else:
            box.prop(sc, "ttfe_cols")
        box.prop(sc, "ttfe_size")
        box.prop(sc, "ttfe_res")
        box.prop(sc, "ttfe_fill")
        box.operator("ttfe.import_glyphs", icon='OUTLINER_OB_FONT')

        box = col.box()
        box.label(text="3. Edit", icon='EDITMODE_HLT')
        box.operator("ttfe.edit_selected", icon='EDITMODE_HLT')
        box.operator("ttfe.toggle_fill", icon='MESH_CIRCLE')
        box.label(text="Move points and Bezier handles", icon='INFO')

        box = col.box()
        box.label(text="4. Save", icon='EXPORT')
        box.prop(sc, "ttfe_save_path", text="")
        box.prop(sc, "ttfe_tol")
        box.prop(sc, "ttfe_fixdir")
        mb = box.box()
        mb.label(text="Hebrew points (niqqud)", icon='FONT_DATA')
        mb.operator("ttfe.make_anchors", icon='EMPTY_AXIS')
        mb.prop(sc, "ttfe_fix_marks")
        mb.prop(sc, "ttfe_fix_metrics")
        box.operator("ttfe.save_font", icon='FILE_TICK')


classes = (
    TTFE_OT_install_fonttools,
    TTFE_OT_import,
    TTFE_OT_make_anchors,
    TTFE_OT_edit,
    TTFE_OT_toggle_fill,
    TTFE_OT_save,
    TTFE_PT_main,
)


def register():
    modules_dir()
    sc = bpy.types.Scene
    sc.ttfe_font_path = StringProperty(name="Font", subtype='FILE_PATH',
                                       description="Path to a .ttf file")
    sc.ttfe_source = EnumProperty(
        name="Import",
        items=[
            ('TEXT', "Typed text", "Import only the characters typed in the Text field"),
            ('ALL_CMAP', "All characters", "Import every character the font maps to a glyph, "
                                           "laid out in a grid ordered by Unicode"),
            ('ALL_GLYPHS', "All glyphs (incl. unmapped)",
             "Import every glyph in the font, including alternates, ligatures and "
             "other glyphs with no key assigned"),
        ],
        default='TEXT')
    sc.ttfe_weight = FloatProperty(
        name="Weight (wght)", default=400.0, min=1.0, max=1000.0,
        description="Weight to import from a variable font (clamped to the font's range)")
    sc.ttfe_axes = StringProperty(
        name="Other axes", default="",
        description="Other variable axes as text, e.g. 'wdth=87 opsz=14'. Unlisted axes use the font's default")
    sc.ttfe_cols = IntProperty(name="Columns", default=16, min=1, max=200,
                               description="Glyphs per row in the grid")
    sc.ttfe_text = StringProperty(name="Text", default="Aa",
                                  description="Characters to import")
    sc.ttfe_res = IntProperty(name="Display resolution", default=12, min=1, max=64,
                              description="Curve preview smoothness in the viewport only")
    sc.ttfe_fill = BoolProperty(
        name="Fill glyphs", default=False,
        description="Show a filled preview. Blender fills overlapping contours with an even-odd "
                    "rule, so glyphs built from overlapping parts (Hebrew, accents, ...) can look "
                    "cut up even though the outline is correct")
    sc.ttfe_fixdir = BoolProperty(
        name="Auto-fix contour direction", default=False,
        description="Re-orient contours on save (outer = clockwise, holes = counter-clockwise). "
                    "Only enable if you drew NEW shapes/holes; it can break glyphs with "
                    "overlapping parts")
    sc.ttfe_size = FloatProperty(name="Size (BU / em)", default=1.0, min=0.001,
                                 description="Blender units per em square")
    sc.ttfe_tol = FloatProperty(
        name="Curve tolerance", default=0.5, min=0.01, max=10.0,
        description="Max error in font units when converting Bezier curves back to "
                    "TrueType quadratic curves. Lower = more points, more accurate")
    sc.ttfe_save_path = StringProperty(
        name="Output", subtype='FILE_PATH',
        description="Output .ttf path. Empty = '<original>_edited.ttf' next to the original")
    sc.ttfe_fix_marks = BoolProperty(
        name="Position points on save (GPOS)", default=True,
        description="On save, write OpenType mark-to-base and mark-to-mark positioning for "
                    "every Hebrew letter/point of the font, using the anchor Empties where "
                    "they exist and bounding-box defaults elsewhere. Also sets GDEF classes")
    sc.ttfe_fix_metrics = BoolProperty(
        name="Fix side bearings", default=True,
        description="Points get zero advance; letters whose ink overruns their advance "
                    "width are widened so it cannot spill into the neighbouring letter")
    for c in classes:
        bpy.utils.register_class(c)


def unregister():
    for c in reversed(classes):
        bpy.utils.unregister_class(c)
    sc = bpy.types.Scene
    for p in ("ttfe_font_path", "ttfe_weight", "ttfe_axes", "ttfe_source", "ttfe_cols", "ttfe_text", "ttfe_res", "ttfe_fill", "ttfe_fixdir", "ttfe_size", "ttfe_tol", "ttfe_save_path", "ttfe_fix_marks", "ttfe_fix_metrics"):
        if hasattr(sc, p):
            delattr(sc, p)


if __name__ == "__main__":
    register()
