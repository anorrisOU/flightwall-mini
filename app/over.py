"""What a followed plane is over, from GeoNames (free; needs a username, "geonames" in config.json)."""
URL = "https://secure.geonames.org/"


async def over(get, user, lat, lon):
    """"Cleveland, OH", "Halifax, Canada", "North Atlantic Ocean", or a state or province when no city is near. None if unknown."""
    async def ask(what, **more):
        d = await get(URL + what, params={"lat": f"{lat:.3f}", "lng": f"{lon:.3f}", "username": user, **more})
        if "status" in d and "ocean" not in what:
            if d["status"].get("value") != 15:          # 15: nothing there; anything else is the account or its limit
                raise ValueError(d["status"].get("message"))
        return d
    towns = (await ask("findNearbyPlaceNameJSON", cities="cities15000", radius="80")).get("geonames")
    if towns:
        t = towns[0]
        return f"{t['name']}, {t.get('adminCode1') if t.get('countryCode') == 'US' else t.get('countryName')}"
    sea = (await ask("oceanJSON")).get("ocean")
    if sea:
        return sea["name"]
    land = await ask("countrySubdivisionJSON")
    return land.get("adminName1") or land.get("countryName")
