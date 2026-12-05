import configparser
import base64
from dataclasses import replace
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile

from PIL import Image, ImageDraw
import numpy as np

from trackbench.cartography import Frame, SWAY, _font, _map_panel, render_maps
from trackbench.backend.geography import LocalFrame
from trackbench.export import export_ac
from trackbench.geometry import Mesh, TrackModel


def street(x):
    vertices = ((x-3,2,0),(x+3,2,0),(x-3,2,120),(x+3,2,120))
    return Mesh("1ROAD_"+str(x),"road",vertices,((0,2,1),(1,2,3)),
                ((0,1,0),)*4,((0,0),(1,0),(0,1),(1,1)))


def model():
    return TrackModel("海滨支路","test",False,6,((0,2,0),(0,2,120)),
                      (0,120),(street(0),street(60)),"test")


def pixel_reader(ini, image):
    cfg = configparser.ConfigParser()
    cfg.read_string(ini)
    par = cfg["PARAMETERS"]
    alpha = Image.open(BytesIO(image)).getchannel("A")
    assert alpha.size == (par.getint("WIDTH"),par.getint("HEIGHT"))
    def sample(x,z):
        u = round((x+par.getfloat("X_OFFSET"))/par.getfloat("SCALE_FACTOR"))
        v = round((z+par.getfloat("Z_OFFSET"))/par.getfloat("SCALE_FACTOR"))
        return alpha.getpixel((u,v)) if 0<=u<alpha.width and 0<=v<alpha.height else 0
    return sample


class CartographyTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "darwin", "macOS system fonts")
    def test_macos_poster_font_has_distinct_chinese_glyphs(self):
        for bold in (False, True):
            with self.subTest(bold=bold):
                font = _font(24, bold)
                self.assertNotEqual(bytes(font.getmask("赛")), bytes(font.getmask("道")))

    def test_geographic_snapshot_preserves_context_beyond_selected_road_and_north_is_up(self):
        world = LocalFrame(22.55,114.23)
        frame = Frame(1.,120.,60.,(240,120))
        s,w = world.to_wgs84(-120,60).lat, world.to_wgs84(-120,60).lon
        n,e = world.to_wgs84(120,-60).lat, world.to_wgs84(120,-60).lon
        canvas = Image.new("RGB",(480,240),"white")
        ink = ImageDraw.Draw(canvas)
        # Sea, park, building and main-road fill from a colour basemap.
        swatches = [(170,211,223),(182,213,156),(218,208,200),(243,194,136)]
        for i,color in enumerate(swatches):
            ink.rectangle((10+i*80,76,72+i*80,160),fill=color)
        # A street outside the eventual L-shaped selection, at X=52 and Z=-38.
        ImageDraw.Draw(canvas).line((344,17,344,70),fill="#272727",width=8)
        out = BytesIO()
        canvas.save(out,"PNG")
        snapshot = {"data":base64.b64encode(out.getvalue()).decode(),"bounds":[s,w,n,e],
                    "projection":"EPSG:4326","attribution":"© OpenStreetMap contributors"}
        scene = {"origin_wgs84":{"lat":world.lat,"lon":world.lon}}
        image,credit = _map_panel(frame,scene,{"snapshot":snapshot},[],None)
        self.assertIn("OpenStreetMap",credit)
        self.assertLess(image.getpixel((172,22))[0],160)
        self.assertGreater(image.getpixel((172,98))[0],235)
        self.assertGreater(image.getpixel((40,22))[0],235)
        for i,color in enumerate(swatches):
            self.assertEqual(image.getpixel((20+i*40,60)),color)

    def test_cover_highlights_only_modelled_roads_on_the_colour_map(self):
        world = LocalFrame(22.55,114.23)
        area = {"mode":"area","origin_wgs84":{"lat":world.lat,"lon":world.lon}}
        frame = Frame.fit((-3,0,63,120),(755,413),24)
        nw = world.to_wgs84(-frame.dx,-frame.dz)
        se = world.to_wgs84(frame.size[0]*frame.scale-frame.dx,frame.size[1]*frame.scale-frame.dz)
        base = Image.new("RGB",frame.size,(169,211,223))
        x,z = frame.points(np.array([[30.,60.]]))[0]
        ImageDraw.Draw(base).line((x,0,x,412),fill=(243,193,133),width=8)
        png = BytesIO()
        base.save(png,"PNG")
        snap = {"data":base64.b64encode(png.getvalue()).decode(),"bounds":[se.lat,nw.lon,nw.lat,se.lon],
                "attribution":"© OpenStreetMap contributors","projection":"EPSG:4326"}
        art = render_maps(model(),{"scene":area,"cartography":{"snapshot":snap}})
        cover = Image.open(BytesIO(art["poster"]))
        for east in (0.,60.):
            u,v = frame.points(np.array([[east,60.]]))[0]
            self.assertEqual(cover.getpixel((30+u,67+v)),SWAY)
        self.assertEqual(cover.getpixel((30+x,67+z)),(243,193,133))
        self.assertEqual(cover.getpixel((30+x+12,67+z)),(169,211,223))

    def test_offline_context_distinguishes_main_streets_and_cycleways(self):
        world = LocalFrame(22.55,114.23)
        scene = {"origin_wgs84":{"lat":world.lat,"lon":world.lon}}
        features = []
        for x,kind in ((30,"primary"),(70,"cycleway")):
            points = [world.to_wgs84(x,z) for z in (10,90)]
            features.append({"geometry":{"type":"LineString","coordinates":[[p.lon,p.lat] for p in points]},
                             "properties":{"highway":kind}})
        base,_ = _map_panel(Frame(1,0,0,(100,100)),scene,{"context":{"features":features}},[],None)
        self.assertEqual(base.getpixel((30,50)),(241,181,137))
        self.assertEqual(base.getpixel((70,50)),(128,154,170))
        self.assertEqual(base.getpixel((50,50)),(242,239,229))

    def test_areas_include_disconnected_streets_but_never_join_them(self):
        for mode in ("free_roam","area_with_route"):
            with self.subTest(mode=mode):
                art = render_maps(model(),{"scene":{"mode":"area","drive_mode":mode,"network_length_m":240}})
                sample = pixel_reader(art["map_ini"], art["minimap"])
                self.assertEqual([sample(x,60) for x in (0,30,60)],[255,0,255])
                poster = Image.open(BytesIO(art["poster"]))
                self.assertEqual(poster.size,(1120,630))
                pixels = np.asarray(poster.convert("RGB"),dtype=int)
                self.assertGreater(np.all(pixels==[24,188,169],axis=2).sum(),200)
                self.assertEqual(poster.getpixel((5,600)),(255,255,255))
        art = render_maps(model(),{"scene":{"mode":"route"}})
        sample = pixel_reader(art["map_ini"],art["minimap"])
        self.assertEqual([sample(0,84),sample(60,84)],[255,0])

    def test_cm_full_network_title_and_true_in_game_map(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"roads.zip"
            export_ac(model(),path,"shore",metadata={"scene":{"mode":"area","network_length_m":240}})
            with ZipFile(path) as package:
                root = "content/tracks/shore/"
                info = json.loads(package.read(root+"ui/ui_track.json"))
                self.assertIn("全路网",info["name"])
                self.assertEqual(info["length"],"240")
                self.assertNotIn("run",info)
                sample = pixel_reader(package.read(root+"data/map.ini").decode(),package.read(root+"map.png"))
                self.assertEqual(sample(60,30),255)
                rgba = np.asarray(Image.open(BytesIO(package.read(root+"map.png"))))
                self.assertTrue(((rgba[:,:,3]>160)&(rgba[:,:,0]<90)).any())
                self.assertNotEqual(package.read(root+"ui/preview.png"),package.read(root+"ui/outline.png"))

    def test_every_roundtrip_layout_has_its_own_calibration_and_cover(self):
        forward = model()
        back = replace(forward, name="返程",centerline=((60,2,120),(60,2,0)))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/"layouts.zip"
            export_ac(forward,path,"shore",layouts={"outbound":forward,"return":back})
            with ZipFile(path) as package:
                for layout, xs in (("outbound",(0,60)),("return",(60,0))):
                    root = "content/tracks/shore/"
                    sample = pixel_reader(package.read(f"{root}{layout}/data/map.ini").decode(),
                                          package.read(f"{root}{layout}/map.png"))
                    self.assertEqual([sample(x,50) for x in xs],[255,0])
                    self.assertIn(f"{root}ui/{layout}/preview.png",package.namelist())
