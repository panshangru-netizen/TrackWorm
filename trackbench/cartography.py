"""Project-derived CM artwork and calibrated AC navigation maps."""

from dataclasses import dataclass
from functools import lru_cache
from io import BytesIO
from math import ceil, floor, log10
import os
from pathlib import Path
import sys

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

from .backend.progress import checkpoint
from .materials import is_ground, is_road

SWAY = (24,188,169)


def _png(image):
    stream = BytesIO()
    image.save(stream, format="PNG", compress_level=5)
    return stream.getvalue()


@dataclass(frozen=True)
class Frame:
    scale: float
    dx: float
    dz: float
    size: tuple

    @classmethod
    def fit(cls, bounds, size, margin, tight=False):
        xmin, zmin, xmax, zmax = bounds
        w, h = size
        scale = max((xmax-xmin)/(w-2*margin), (zmax-zmin)/(h-2*margin), .025)
        if tight:
            w = min(w, max(2*margin+1, ceil((xmax-xmin)/scale)+2*margin))
            h = min(h, max(2*margin+1, ceil((zmax-zmin)/scale)+2*margin))
        return cls(scale, w*.5*scale - (xmax+xmin)*.5, h*.5*scale - (zmin+zmax)*.5, (w,h))

    def points(self, xz):
        return np.rint((xz + [self.dx, self.dz])/self.scale).astype(np.int32)


def _bounds(arrays):
    extents = [(a.min(axis=0), a.max(axis=0)) for a in arrays if len(a)]
    if not extents:
        return (0., 0., 1., 1.)
    low = np.min([e[0] for e in extents], axis=0)
    high = np.max([e[1] for e in extents], axis=0)
    return (*low, *high)


def _xz(vertices):
    return np.asarray(vertices, dtype=float).reshape(-1,3)[:, (0,2)]


def _segments(meshes, predicate):
    return [(np.asarray(m.positions, dtype=float), np.asarray(m.triangles, dtype=np.int32))
            for m in meshes if predicate(m.material) and m.triangles]


def _mask(frame, roads, line, all_roads, progress=None):
    mask = Image.new("L", frame.size)
    ink = ImageDraw.Draw(mask)
    if all_roads or not len(line):
        for vertices, faces in roads:
            pixels = frame.points(vertices[:,(0,2)])[faces].reshape(-1,6).tolist()
            for i, triangle in enumerate(pixels):
                if i % 4096 == 0:
                    checkpoint(progress)
                ink.polygon(triangle, fill=255)
        if roads:
            return mask.filter(ImageFilter.MaxFilter(3))
    if len(line) > 1:
        ink.line(frame.points(line).reshape(-1).tolist(), fill=255, width=3, joint="curve")
    return mask


def _terrain(frame, ground, progress):
    result = Image.new("RGBA", frame.size)
    pen = ImageDraw.Draw(result)
    if not ground:
        return result
    low = min(float(v[:,1].min()) for v,_ in ground)
    high = max(float(v[:,1].max()) for v,_ in ground)
    for vertices, faces in ground:
        pixels = frame.points(vertices[:,(0,2)])[faces].reshape(-1,6).tolist()
        tri = vertices[faces]
        normals = np.cross(tri[:,1]-tri[:,0], tri[:,2]-tri[:,0])
        normals *= np.where(normals[:,1:2]<0, -1., 1.)
        normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-8)
        light = np.clip(normals @ np.array([-.55,.62,-.55]), -.45, 1.)
        altitude = (tri[:,:,1].mean(axis=1)-low)/max(1.,high-low)
        # Hypsometric tints follow the elevation of the exported mesh.
        stops = np.array([[155,177,142],[203,187,151],[225,214,195]])
        colors = np.column_stack([np.interp(altitude,[0,.55,1],channel) for channel in stops.T])
        rgb = (colors + (light[:,None]-.58)*54).clip(0,255).astype(np.uint8).tolist()
        for i, (triangle, color) in enumerate(zip(pixels,rgb)):
            if i % 4096 == 0:
                checkpoint(progress)
            pen.polygon(triangle, fill=(*color,255))
        if high-low > 3:
            levels = np.linspace(low,high,13)[1:-1]
            elevations = tri[:,:,1]
            minimum, maximum = elevations.min(axis=1), elevations.max(axis=1)
            for level in levels:
                crossing = tri[(minimum<level) & (maximum>=level)]
                lines = np.zeros((len(crossing),2,2))
                filled = np.zeros(len(crossing),dtype=int)
                for i,j in ((0,1),(1,2),(2,0)):
                    a,b = crossing[:,i],crossing[:,j]
                    which = np.flatnonzero((a[:,1]<level) != (b[:,1]<level))
                    t = ((level-a[which,1])/(b[which,1]-a[which,1]))[:,None]
                    lines[which,filled[which]] = (a[which]+t*(b[which]-a[which]))[:,(0,2)]
                    filled[which] += 1
                for segment in frame.points(lines[filled==2]).reshape(-1,4).tolist():
                    pen.line(segment, fill=(147,135,109,255))
    return result


@lru_cache(maxsize=20)
def _font(size, bold=False):
    win = Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts"
    candidates = [(win / ("msyhbd.ttc" if bold else "msyh.ttc"), 0),
                  ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 0),
                  ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf", 0)]
    if sys.platform == "darwin":
        system = Path("/System/Library/Fonts")
        candidates[:0] = [(system / "Hiragino Sans GB.ttc", 2 if bold else 0),
                          (system / ("STHeiti Medium.ttc" if bold else "STHeiti Light.ttc"), 1)]
    for file, index in candidates:
        try:
            return ImageFont.truetype(str(file), size, index=index)
        except OSError:
            continue
    return ImageFont.load_default(size=size)


def _fit_text(pen, text, width, size):
    font = _font(size,True)
    if pen.textlength(text,font=font) <= width:
        return text, font
    font = _font(max(20, size-6), True)
    while text and pen.textlength(text+"…", font=font) > width:
        text = text[:-1]
    return text+"…", font


def drive_mode(scene):
    if scene.get("mode") == "area":
        return "area_with_route" if scene.get("drive_mode") == "area_with_route" else "free_roam"
    if scene.get("mode") == "terrain":
        return "terrain"
    return scene.get("drive_mode","navigation")


LABELS = {"free_roam":"全路网 · 自由漫游", "area_with_route":"全路网 · 指定路线",
          "manual":"A/B · 自定义路线", "navigation":"A/B · 导航路线", "terrain":"地形"}


def _wire(frame, scene, network, area, roads, route, progress):
    # Each way is drawn separately so an unconnected cul-de-sac never joins another.
    features = network.get("features", [])
    origin = scene.get("origin_wgs84") or {}
    if not area or not features or not {"lat","lon"} <= origin.keys():
        return _mask(frame,roads,route,area,progress)
    from .backend.geography import LocalFrame
    world = LocalFrame(origin["lat"],origin["lon"])
    mask = Image.new("L",tuple(n*3 for n in frame.size))
    pen = ImageDraw.Draw(mask)
    for i,f in enumerate(features):
        if i%256==0:
            checkpoint(progress)
        geometry = f.get("geometry") or {}
        if geometry.get("type") != "LineString":
            continue
        xy = np.asarray(geometry["coordinates"], dtype=float)
        if len(xy)<2:
            continue
        xz = (xy[:,:2]-[world.lon,world.lat])*[world.east_scale,-world.north_scale]
        pts = np.rint((xz+[frame.dx,frame.dz])*3/frame.scale).astype(np.int32)
        pen.line(pts.reshape(-1).tolist(), fill=255, width=4, joint="curve")
    return mask.resize(frame.size,Image.Resampling.LANCZOS)


def _frame_origin(scene):
    from .backend.geography import Bounds, LocalFrame
    origin = scene.get("origin_wgs84") or {}
    if "lat" in origin and "lon" in origin:
        return LocalFrame(origin["lat"],origin["lon"])
    bounds = scene.get("bounds")
    return Bounds(*bounds).frame() if bounds else None


def _context_map(frame, world, context, relief, progress):
    image = Image.new("RGB",frame.size,"#f2efe5")
    if relief is not None:
        image.paste(relief,mask=relief.getchannel("A"))
    if world is None:
        return image, False
    pen = ImageDraw.Draw(image)
    names = set()
    labels = []
    lines = []
    for i, feature in enumerate((context or {}).get("features",[])[:5000]):
        if i%256==0:
            checkpoint(progress)
        geom = feature.get("geometry",{})
        if geom.get("type")!="LineString":
            continue
        xy = np.asarray(geom.get("coordinates",[]),dtype=float)
        if xy.ndim!=2 or len(xy)<2 or xy.shape[1]<2 or not np.isfinite(xy[:,:2]).all():
            continue
        xz = (xy[:,:2]-[world.lon,world.lat])*[world.east_scale,-world.north_scale]
        points = frame.points(xz).clip(-100000,100000)
        if np.any(points.max(axis=0)<0) or np.any(points.min(axis=0)>=frame.size):
            continue
        props = feature.get("properties",{})
        kind = props.get("highway")
        if kind in ("motorway","trunk","primary"):
            style = (4,"#c49071","#f1b589")
        elif kind in ("secondary","tertiary"):
            style = (3,"#b39d72","#f8e3a7")
        elif kind in ("path","footway","bridleway","steps","pedestrian","cycleway"):
            style = (1,None,"#809aaa" if kind=="cycleway" else "#b39883")
        else:
            style = (2,"#b2ada0","#fffdf8")
        lines.append((points.reshape(-1).tolist(),*style))
        name = props.get("name")
        x,y = points[len(points)//2]
        if isinstance(name,str) and name and name not in names and 32<x<frame.size[0]-65 and 20<y<frame.size[1]-30:
            labels.append((int(x),int(y),name[:22]))
            names.add(name)
    for points,width,casing,_ in lines:
        if casing:
            pen.line(points,fill=casing,width=width+2,joint="curve")
    for points,width,_,ink in lines:
        pen.line(points,fill=ink,width=width,joint="curve")
    placed = []
    for x,y,label in labels:
        box = pen.textbbox((x+3,y-3),label,font=_font(11),anchor="ls")
        if any(box[0]<r+8 and l-8<box[2] and box[1]<b+6 and t-6<box[3] for l,t,r,b in placed):
            continue
        pen.text((x+3,y-3),label,font=_font(11),anchor="ls",fill="#494d4d",stroke_width=1,stroke_fill="#fffdf8")
        placed.append(box)
    return image, bool(lines)


def _snapshot_layer(frame,world,snapshot):
    """Inverse-map each output pixel into the actual bounds of the saved map view."""
    if world is None or not snapshot:
        return None
    from .backend.map_backdrop import decode_snapshot
    try:
        source, bounds = decode_snapshot(snapshot)
    except (ValueError, OSError, TypeError):
        return None
    w,h = source.size
    scale_x = w / (bounds.east-bounds.west)
    scale_y = h / (bounds.north-bounds.south)
    a = frame.scale*scale_x/world.east_scale
    e = frame.scale*scale_y/world.north_scale
    c = (world.lon-frame.dx/world.east_scale-bounds.west)*scale_x
    f = (bounds.north-world.lat-frame.dz/world.north_scale)*scale_y
    if c>=w or f>=h or c+frame.size[0]*a<=0 or f+frame.size[1]*e<=0:
        return None
    return source.convert("RGBA").transform(frame.size,Image.Transform.AFFINE,(a,0,c,0,e,f),
                           resample=Image.Resampling.BILINEAR,fillcolor=(0,0,0,0))


def _map_panel(frame,scene,backdrop,ground,progress):
    world = _frame_origin(scene)
    relief = _terrain(frame,ground,progress) if ground else None
    base, context_drawn = _context_map(frame,world,backdrop.get("context"),relief,progress)
    shot = _snapshot_layer(frame,world,backdrop.get("snapshot"))
    if shot is not None:
        base.paste(shot,mask=shot.getchannel("A"))
    credit = (backdrop["snapshot"]["attribution"] if shot is not None else
              (backdrop.get("context") or {}).get("attribution","© OpenStreetMap contributors") if context_drawn else "")
    return base, credit


def _poster(model, scene, network, backdrop, mode, area, roads, ground, route, progress):
    width, height = 1120, 630
    cover = Image.new("RGB",(width,height),"#ffffff")
    pen = ImageDraw.Draw(cover)
    pen.rectangle((0,0,140,5), fill=SWAY)
    pen.text((31,17),"TrackWorm",font=_font(23,True),fill="#23343c")
    label = LABELS.get(mode, "赛道")
    pen.text((width-30,22),label,font=_font(19),fill="#3a3a3a",anchor="rt")
    ground_bounds = _bounds([v[:,(0,2)] for v,_ in ground+roads] + [route])
    frame = Frame.fit(ground_bounds,(755,413),24)
    surface, credit = _map_panel(frame,scene,backdrop,ground,progress)
    fine = Frame(frame.scale/2,frame.dx,frame.dz,tuple(n*2 for n in frame.size))
    coverage = _mask(fine,roads,route,area,progress).resize(frame.size,Image.Resampling.LANCZOS)
    surface.paste("#396569",mask=coverage.filter(ImageFilter.MaxFilter(3)).point(lambda a: a*.7))
    surface.paste(SWAY if mode!="area_with_route" else (151,216,209),mask=coverage)
    if len(route) > 1 and mode not in ("free_roam","terrain"):
        path = frame.points(route)
        drawing = ImageDraw.Draw(surface)
        drawing.line(path.reshape(-1).tolist(),fill="#303b40",width=5,joint="curve")
        drawing.line(path.reshape(-1).tolist(),fill=SWAY,width=3,joint="curve")
        for (x,z),mark,ink in zip((path[0],path[-1]),("A","B"),("#146d66","#a65b31")):
            drawing.ellipse((x-8,z-8,x+8,z+8), fill=ink, outline="#ffffff",width=2)
            drawing.text((x,z),mark,font=_font(10,True),fill="#ffffff",anchor="mm")
    cover.paste(surface,(30,67))
    if credit:
        credit = str(credit)[:150]
        font = _font(10)
        w = min(726,round(pen.textlength(credit,font=font)))
        pen.rectangle((780-w-6,461,784,479),fill="#ffffff")
        pen.text((780,470),credit,font=font,anchor="rm",fill="#3b3b3b")
    right = (808,67,1090,480)
    pen.rectangle(right,fill="#edf3f5")
    pen.text((828,87),"全路网线图" if area else "路线图" if mode!="terrain" else "地形范围",
             fill="#324b58",font=_font(19,True))
    pen.polygon([(1063,94),(1059,104),(1063,102),(1067,104)],fill="#607987")
    pen.text((1063,91),"N",font=_font(9,True),fill="#607987",anchor="ms")
    inset = Frame.fit(_bounds([v[:,(0,2)] for v,_ in roads] if area else [route]) if mode!="terrain"
                      else ground_bounds,(246,264),15)
    inset_mask = _wire(inset,scene,network,area,roads,route,progress)
    if mode=="terrain":
        relief = _terrain(inset,ground,progress)
        cover.paste(relief,(826,151),relief)
    else:
        cover.paste("#354f5c",(826,151,1072,415),inset_mask)
        if mode=="area_with_route" and len(route)>1:
            pts = inset.points(route)+[826,151]
            pen.line(pts.reshape(-1).tolist(),fill="#202020",width=4,joint="curve")
            pen.line(pts.reshape(-1).tolist(),fill=SWAY,width=2,joint="curve")
    metres = scene.get("network_length_m") if mode=="free_roam" else model.length
    title, title_font = _fit_text(pen,model.name,1040,36)
    pen.text((31,503),title,font=title_font,fill="#191919")
    pen.line((30,570,1090,570),fill="#cfcfcf")
    stats = "地形俯视" if mode=="terrain" else (
        ("路网总长" if mode=="free_roam" else "路线长度")+f"  {metres/1000:.2f} km"
        if isinstance(metres,(float,int)) and metres>0 else label)
    pen.text((31,585),stats,font=_font(17),fill="#454545")
    target = frame.scale*100
    step = 10**floor(log10(target))
    ruler = max(factor*step for factor in (1,2,5,10) if factor*step<=target)
    left = 1090-round(ruler/frame.scale)
    pen.line((left,604,1090,604),fill="#506878",width=2)
    for x in (left,1090):
        pen.line((x,598,x,605),fill="#506878",width=2)
    units = f"{ruler/1000:g} km" if ruler>=1000 else f"{ruler:g} m"
    pen.text((1090,597),units,font=_font(12),fill="#425a67",anchor="rs")
    return _png(cover)


def render_maps(model, metadata=None, *, progress=None):
    metadata = metadata or {}
    scene = metadata.get("scene", {})
    network = metadata.get("road_network") or scene.get("road_network") or {}
    mode = drive_mode(scene)
    area = mode in ("free_roam","area_with_route")
    route = _xz(model.centerline)
    roads = _segments(model.meshes,is_road)
    ground = _segments(model.meshes,is_ground)
    # The native minimap uses X/Z in metres. North is negative Z in the AC model.
    # A standalone round-trip layout shows its own line; a region retains every driveable fork.
    native_bounds = _bounds([v[:,(0,2)] for v,_ in roads] if area and roads else [route])
    if mode == "terrain" and ground:
        native_bounds = _bounds([v[:,(0,2)] for v,_ in ground])
    frame = Frame.fit(native_bounds,(1024,1024),20,tight=True)
    mask = _mask(frame,roads,route,area,progress)
    outline_frame = Frame.fit(native_bounds,(400,400),22)
    outline = _mask(outline_frame,roads,route,area,progress)
    if mode == "terrain":
        mask = _mask(frame,ground,route,True,progress).filter(ImageFilter.FIND_EDGES)
        outline = _mask(outline_frame,ground,route,True,progress).filter(ImageFilter.FIND_EDGES)
    def transparent(alpha):
        image = Image.new("RGBA",alpha.size,"white")
        image.putalpha(alpha)
        return _png(image)
    # A dark outside edge keeps the native white road visible against daylight and snow.
    border = mask.filter(ImageFilter.MaxFilter(3))
    native = Image.new("RGBA",frame.size,(30,30,30))
    native.putalpha(border.filter(ImageFilter.GaussianBlur(.30)))
    core = Image.new("RGBA",frame.size,"white")
    core.putalpha(mask)
    native.alpha_composite(core)
    ini = (f"[PARAMETERS]\nWIDTH={frame.size[0]}\nHEIGHT={frame.size[1]}\n"
           f"X_OFFSET={frame.dx:.9f}\nZ_OFFSET={frame.dz:.9f}\nMARGIN=20\n"
           f"SCALE_FACTOR={frame.scale:.12g}\nDRAWING_SIZE=10\n")
    return {"minimap":_png(native), "map_ini":ini, "outline":transparent(outline),
            "poster":_poster(model,scene,network,metadata.get("cartography") or {},mode,area,roads,ground,route,progress)}
