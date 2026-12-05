"""Road width transitions, cross-sections and constrained shoulder breaklines."""

from collections import defaultdict
from dataclasses import replace
from itertools import groupby
from math import atan2, ceil, cos, hypot, radians

import numpy as np
from shapely import polygonize, get_parts, get_coordinates, line_interpolate_point
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import unary_union

from .progress import checkpoint
from .road_profile import key


def _bend(a, b, c, width, extent, pinned=False):
    """Ease curvature in and out over both approaches, bounded by actual road clearance."""
    ux, uz = b[0]-a[0], b[1]-a[1]
    vx, vz = c[0]-b[0], c[1]-b[1]
    first, second = hypot(ux, uz), hypot(vx, vz)
    if min(first, second) < .1:
        return (b,)
    ux, uz, vx, vz = ux/first, uz/first, vx/second, vz/second
    angle = atan2(ux*vz-uz*vx, ux*vx+uz*vz)
    if abs(angle) < radians(.25) or abs(angle) > radians(179.5):
        return (b,)
    # Curvature ramps linearly into a constant-radius arc, then back to zero.
    # Distributing the turn in metres avoids concentrating most of the heading
    # change at the apex of a spline between sparse OSM nodes.
    approach = min(.48*first, .48*second, 65.)
    transition = .16
    count = 2*max(2, ceil(abs(angle)/(2*radians(3)*(1-transition))), ceil(approach/3.5))
    def unit_curve(count):
        t = (np.arange(count)+.5)/count
        heading = np.where(t<transition, t*t/(2*transition),
                           np.where(t>1-transition, 1-transition-(1-t)**2/(2*transition),
                                    t-transition/2)) * (angle/(1-transition))
        travel = np.cumsum(np.column_stack((np.cos(heading),np.sin(heading))),axis=0)
        travel *= 2*cos(angle/2)/hypot(*travel[-1])
        shape = np.vstack(([0.,0.],travel))
        shape[:,0] -= 1.
        mid = shape[count//2].copy()
        if pinned:
            u = np.linspace(0.,1.,count+1)
            shape -= ((4*u*(1-u))**3)[:,None]*mid
        return shape, hypot(*mid)
    shape, deviation = unit_curve(count)
    if pinned:
        vectors=np.diff(shape,axis=0)
        bearings=np.unwrap(np.arctan2(vectors[:,1],vectors[:,0]))
        largest=np.max(np.abs(np.diff(bearings)))
        if largest>radians(3.5):
            count=min(960,2*ceil(.5*count*largest/radians(3.3)))
            shape,deviation=unit_curve(count)
    # Keep the normal displacement at an unmeasured bend within one lane.
    tolerance = min(3.1, max(1.0, .60*width))
    trim = min(approach, tolerance/max(deviation,1.e-9))
    offsets=shape @ np.array(((ux,uz),(-uz,ux)))
    for _ in range(7):
        arc=offsets*trim+b
        arc[0]=(b[0]-trim*ux,b[1]-trim*uz)
        arc[-1]=(b[0]+trim*vx,b[1]+trim*vz)
        if pinned:
            arc[count//2]=b
        if extent is None or extent.covers(LineString(arc)):
            return tuple(map(tuple,arc.tolist()))
        trim *= .5
    return (b,)


def rounded_alignments(roads, *, extent=None, protected=()):
    """Round bends across OSM way boundaries while preserving branches, ends and direction."""
    fixed = {key(p) for p in protected}
    neighbours = defaultdict(set)
    sizes = {}
    # Splitting an OSM way at an existing vertex can leave two coordinates
    # a few nanometres apart. They represent one bend, in either direction.
    chains = [[p for p,_ in groupby(map(key, road.line.coords))] for road in roads]
    for road, points in zip(roads, chains):
        for a, b in zip(points, points[1:]):
            if a != b:
                neighbours[a].add(b)
                neighbours[b].add(a)
        for p in points:
            sizes[p] = min(sizes.get(p, road.width), road.width)
    curves = {}
    for p, adj in neighbours.items():
        if len(adj) == 2:
            a, c = sorted(adj)
            curves[p] = (a, c, _bend(a, p, c, sizes[p], extent, p in fixed))
    result = []
    for road, points in zip(roads, chains):
        ring = road.line.is_ring
        line = []
        for i, p in enumerate(points):
            record = curves.get(p)
            if not record:
                line.append(p)
                continue
            a, c, arc = record
            before = points[i-1] if i else None
            after = points[i+1] if i+1 < len(points) else None
            if before is not None and after is not None and {before, after} != {a, c}:
                line.append(p)
                continue
            if before == c or after == a:
                arc = arc[::-1]
            mid = len(arc)//2
            line.extend(arc[mid:] if i == 0 else arc[:mid+1] if i+1 == len(points) else arc)
        if ring:
            line[-1] = line[0]
        result.append(replace(road, line=LineString(line)))
    return result


def endpoint_widths(roads):
    neighbors = defaultdict(dict)
    for road in roads:
        for p in (road.line.coords[0], road.line.coords[-1]):
            neighbors[key(p)][road.line.normalize().wkb] = road.width
    return {p:sum(ends.values())/len(ends) for p,ends in neighbors.items()}


def width_stations(line,width,ends):
    """Paired edges and paint share exactly the same width through a way boundary."""
    length=line.length
    taper=min(length/2,max(12.,max(abs(w-width) for w in ends)*4))
    coords=np.asarray(line.coords)
    stations=np.unique(np.r_[np.clip(np.r_[0.,np.cumsum(np.linalg.norm(np.diff(coords,axis=0),axis=1))],0.,length),
                             np.linspace(0,taper,max(3,ceil(taper/1.5)+1)),
                             length-np.linspace(0,taper,max(3,ceil(taper/1.5)+1))])
    center=get_coordinates(line_interpolate_point(line,stations))
    before=get_coordinates(line_interpolate_point(line,np.maximum(0.,stations-.12)))
    after=get_coordinates(line_interpolate_point(line,np.minimum(length,stations+.12)))
    vectors=after-before
    normals=np.column_stack((-vectors[:,1],vectors[:,0]))/np.maximum(1.e-9,np.linalg.norm(vectors,axis=1))[:,None]
    weights=np.clip(np.stack((stations,length-stations))/taper,0.,1.)
    weights=1-weights*weights*(3-2*weights)
    widths=width+(ends[0]-width)*weights[0]+(ends[1]-width)*weights[1]
    return center,normals,widths


def footprints(roads, progress=None):
    neighbors=endpoint_widths(roads)
    result = []
    for road in roads:
        checkpoint(progress)
        line, width = road.line, road.width
        ends = [neighbors[key(p)] for p in (line.coords[0],line.coords[-1])]
        if all(abs(w-width) < .01 for w in ends):
            result.append(line.buffer(width/2, quad_segs=8))
            continue
        center,normals,widths=width_stations(line,width,ends)
        left,right=center+normals*widths[:,None]/2,center-normals*widths[:,None]/2
        outline=Polygon(np.concatenate((left,right[::-1])))
        if not outline.is_valid:
            # Extremely tight hairpins can fold the inner edge. Union local quads
            # so only the overlapping inner shoulder is clipped.
            outline=unary_union([Polygon([a,b,d,c]).buffer(0) for a,b,c,d in zip(left,left[1:],right,right[1:])])
        result.append(unary_union([outline,Point(center[0]).buffer(ends[0]/2,quad_segs=12),
                                   Point(center[-1]).buffer(ends[1]/2,quad_segs=12)]))
    return result


def layered_footprints(layers, extent, road_step, progress=None):
    masks = {}
    junctions = defaultdict(dict)
    for level, roads in layers.items():
        masks[level] = unary_union(footprints(roads, progress)).intersection(extent)
        for road in roads:
            for point in (road.line.coords[0], road.line.coords[-1]):
                group = junctions[key(point)]
                group[level] = max(group.get(level,0.),road.width)
    # Rounded endpoint caps of two connected levels occupy the same space
    # while the ramp is still at its joining height. Give those triangles to
    # one deck. Projected crossings without a shared endpoint stay intact.
    for point, widths in junctions.items():
        if len(widths) < 2:
            continue
        levels = sorted(widths, key=lambda n:(abs(n),n))
        for i, level in enumerate(levels[1:],1):
            for prior in levels[:i]:
                cap = Point(point).buffer(max(widths[prior],widths[level])*.6+.1, quad_segs=8)
                masks[level] = masks[level].difference(masks[prior].intersection(cap))
    return {level:shape.segmentize(road_step) for level,shape in masks.items()}


def cross_sections(mask, roads, broad_width, step, progress=None):
    """Imprint left/right station pairs before road and ground are triangulated."""
    cuts = [mask.boundary]
    used = set()
    for road in roads:
        line = road.line.normalize()
        if line.wkb in used:
            continue
        used.add(line.wkb)
        length = line.length
        count = max(1, ceil(length / max(2., step)))
        cuts.append(line.segmentize(step))
        stations = {length*i/count for i in range(1,count)}
        d = 0.
        points = list(line.coords)
        for a, b in zip(points, points[1:-1]):
            d += hypot(b[0]-a[0],b[1]-a[1])
            stations.add(d)
        for i, d in enumerate(sorted(stations)):
            if i % 256 == 0:
                checkpoint(progress)
            p = line.interpolate(d)
            a = line.interpolate(max(0., d-.15))
            b = line.interpolate(min(length, d+.15))
            dx, dz = b.x-a.x, b.y-a.y
            norm = hypot(dx, dz)
            if norm < 1e-6:
                continue
            nx, nz = -dz*broad_width/norm, dx*broad_width/norm
            cuts.append(LineString([(p.x-nx,p.y-nz),(p.x+nx,p.y+nz)]))
    if len(cuts) == 1:
        return [mask], mask
    polygons = polygonize(get_parts(unary_union(cuts)))
    panels = [p for p in polygons.geoms if mask.contains(p.representative_point())]
    # Both meshes use every stamped boundary vertex, including the stations
    # where a sloped deck meets its shoulder.
    return panels, unary_union(panels)


def ground_cells(grid, hole, corridor, shoulder, blend, progress, *, drain=0.):
    from shapely.prepared import prep
    from .progress import update

    # Put vertices on both sides of the shoulder and across the cut/fill.
    # Simplifying only the outer contours leaves the pavement seam exact.
    distances = [shoulder]
    if drain:
        distances.extend((shoulder + drain / 2, shoulder + drain))
    # The shoulder edge and both ditch breaks need to match the height sampler.
    bands = [corridor.buffer(distance, quad_segs=4) for distance in distances]
    if blend:
        outline = corridor.simplify(.12, preserve_topology=True)
        bands.extend(outline.buffer(shoulder + drain + fraction * blend, quad_segs=4)
                     .simplify(.16, preserve_topology=True) for fraction in (.24, .6, 1.))
    boundaries = [prep(band.boundary) for band in bands]
    hole_test = prep(hole)
    count = grid.cell_count()
    for i, cell in enumerate(grid.cells()):
        if i % 48 == 0:
            update(progress, 100*i/count, f"正在生成路肩和地形 {i:,}/{count:,}")
        inside = cell.difference(hole) if hole_test.intersects(cell) else cell
        for band, boundary in zip(bands, boundaries):
            if boundary.intersects(inside):
                yield inside.intersection(band)
                inside = inside.difference(band)
        yield inside
