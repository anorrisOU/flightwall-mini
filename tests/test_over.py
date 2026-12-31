import asyncio, unittest

from app.over import over

NONE = {"status": {"value": 15, "message": "no result"}}


def run(**answers):
    async def get(url, **kw):
        return answers.get(url.rsplit("/", 1)[1][:-4], NONE)
    return asyncio.run(over(get, "u", 41.5, -81.7))


class Over(unittest.TestCase):
    def test_city_ocean_state_nothing(self):
        town = {"geonames": [{"name": "Cleveland", "adminCode1": "OH", "countryCode": "US", "countryName": "United States"}]}
        self.assertEqual(run(findNearbyPlaceName=town), "Cleveland, OH")
        self.assertEqual(run(findNearbyPlaceName={"geonames": []}, ocean={"ocean": {"name": "North Atlantic Ocean"}}), "North Atlantic Ocean")
        self.assertEqual(run(countrySubdivision={"adminName1": "Montana"}), "Montana")
        self.assertIsNone(run())

    def test_account_trouble_is_an_error(self):
        with self.assertRaises(ValueError):
            run(findNearbyPlaceName={"status": {"value": 19, "message": "hourly limit"}})
