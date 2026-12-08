import contextlib
import io
import json
import os
import random
import tempfile
import unittest

from gopro2panoramax import cli
from gopro2panoramax.sharpness import classify, local_medians, sharpness

try:
    from PIL import Image, ImageFilter
except ImportError:  # pragma: no cover
    Image = None


def noisy_image(seed):
    rnd = random.Random(seed)
    im = Image.new("L", (400, 300))
    im.putdata([rnd.randrange(256) for _ in range(400 * 300)])
    return im.convert("RGB")


class ClassifyTests(unittest.TestCase):
    def test_isolated_drop_is_rejected(self):
        scores = [1000] * 10 + [300] + [1000] * 10
        reasons = classify(scores, min_score=0, ratio=0.5)
        self.assertEqual([i for i, r in enumerate(reasons) if r], [10])

    def test_uniform_scores_all_kept(self):
        self.assertTrue(all(r is None for r in classify([900, 950, 1000, 980, 920])))

    def test_absolute_floor(self):
        reasons = classify([100, 120, 110], min_score=300, ratio=0)
        self.assertTrue(all(reasons))

    def test_local_median_excludes_self(self):
        self.assertEqual(local_medians([1, 100, 3], window=1), [100, 2.0, 100])


@unittest.skipIf(Image is None, "Pillow absent")
class FilterTests(unittest.TestCase):
    def test_blurred_image_scores_lower(self):
        im = noisy_image(1)
        self.assertLess(sharpness(im.filter(ImageFilter.GaussianBlur(3))), 0.5 * sharpness(im))

    def test_filter_moves_blurred_and_prunes_geojson(self):
        with tempfile.TemporaryDirectory() as d:
            feats = []
            for i in range(9):
                im = noisy_image(i)
                if i == 4:
                    im = im.filter(ImageFilter.GaussianBlur(3))
                name = "img_%06d.jpg" % (i + 1)
                im.save(os.path.join(d, name), quality=95)
                feats.append({"type": "Feature", "properties": {"file": name}, "geometry": None})
            with open(os.path.join(d, "images.geojson"), "w") as f:
                json.dump({"type": "FeatureCollection", "features": feats}, f)
            with contextlib.redirect_stdout(io.StringIO()):
                rc = cli.main(["filter", d, "--min-sharpness", "0"])
            self.assertEqual(rc, 0)
            self.assertTrue(os.path.exists(os.path.join(d, "_flous", "img_000005.jpg")))
            self.assertFalse(os.path.exists(os.path.join(d, "img_000005.jpg")))
            self.assertTrue(os.path.exists(os.path.join(d, "sharpness.csv")))
            with open(os.path.join(d, "images.geojson")) as f:
                names = [x["properties"]["file"] for x in json.load(f)["features"]]
            self.assertEqual(len(names), 8)
            self.assertNotIn("img_000005.jpg", names)

    def test_dry_run_moves_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            for i in range(9):
                im = noisy_image(i)
                if i == 4:
                    im = im.filter(ImageFilter.GaussianBlur(3))
                im.save(os.path.join(d, "img_%06d.jpg" % (i + 1)), quality=95)
            with contextlib.redirect_stdout(io.StringIO()):
                cli.main(["filter", d, "--min-sharpness", "0", "--dry-run"])
            self.assertFalse(os.path.exists(os.path.join(d, "_flous")))
            self.assertTrue(os.path.exists(os.path.join(d, "sharpness.csv")))


if __name__ == "__main__":
    unittest.main()
