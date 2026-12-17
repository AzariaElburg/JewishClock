#pragma once
// ─────────────────────────────────────────────────────────────────────────────
// Customs that follow the place (the user, 2026-12-12), in one place.
//
// Decided by the place's coordinates, never by the city's name: the name comes
// from an IP lookup that often gives the provider's city; the coordinates are
// what Hebcal itself uses for the times. Set, approved or only looked up alike
// (the user, 2026-12-12: the clock's location is where it is - all things follow it).
//
// Where a city's customs hold: inside its municipal boundary (LocalCustomsAreas.h,
// made by utils/make_custom_areas.py - why the boundary is there: Jerusalem's
// neighbourhoods all keep Purim on the 15th, Mevaseret Zion is a doubt and gets no
// setting, Ma'ale Adumim and Givat Zeev are their own towns; not a distance -
// Neve Yaakov is as far from the Old City as Ma'ale Adumim). The user, 2026-12-12:
// "follow halacha", not 10 km.
//
// Candle lighting: Hebcal asked by coordinates (as the clock asks) gives 20
// minutes before sunset anywhere in Israel and 18 abroad; the custom in
// Jerusalem is 40 and in Haifa and Zikhron Yaakov 30 - Hebcal applies those only
// to a city asked by name (@hebcal/core overrideIsraelCandleMins(); checked
// 2026-12-12: geo=pos with b=40 gives 40). Jerusalem keeps Purim on the 15th.
// Tests ask the clock for the minutes (Calendar.cpp's TUNABLE_SHARED lines) - never a copy.
// ─────────────────────────────────────────────────────────────────────────────
#include "LocalCustomsAreas.h"

namespace LocalCustoms {

struct City {
    const char* name;
    const LocalCustomsAreas::Area& area;   // where its customs hold
    int    candleMinutes;     // before sunset; 0 = Hebcal's own (20 in Israel, 18 abroad)
    bool   purimOn15;         // Purim on 15 Adar (a walled city: Jerusalem)
};

inline constexpr City CITIES[] = {
    { "Jerusalem",      LocalCustomsAreas::AREAS[0], 40, true  },
    { "Haifa",          LocalCustomsAreas::AREAS[1], 30, false },
    { "Zikhron Yaakov", LocalCustomsAreas::AREAS[2], 30, false },
};
inline constexpr int CITY_COUNT = sizeof(CITIES) / sizeof(CITIES[0]);

constexpr bool sameName(const char* a, const char* b) {
    return *a == *b && (*a == 0 || sameName(a + 1, b + 1));
}
static_assert(sizeof(LocalCustomsAreas::AREAS) / sizeof(LocalCustomsAreas::AREAS[0]) == CITY_COUNT,
              "LocalCustomsAreas.h and CITIES list the same cities");
static_assert(sameName(CITIES[0].name, CITIES[0].area.city) && sameName(CITIES[1].name, CITIES[1].area.city)
              && sameName(CITIES[2].name, CITIES[2].area.city), "each city with its own area");

// Inside an area: even-odd over all its rings (holes and separate parts both come out right -
// the same rule make_custom_areas.py checked its places with)
inline bool inside(const LocalCustomsAreas::Area& a, double lat, double lon) {
    bool in = false;
    for (int r = 0; r < a.ringCount; r++) {
        const float (*p)[2] = a.rings[r].points;
        int n = a.rings[r].count;
        for (int i = 0, j = n - 1; i < n; j = i++) {
            double yi = p[i][0], xi = p[i][1], yj = p[j][0], xj = p[j][1];
            if ((yi > lat) != (yj > lat) && lon < (xj - xi) * (lat - yi) / (yj - yi) + xi) in = !in;
        }
    }
    return in;
}

// The city whose customs hold at a place, or nullptr
inline const City* cityAt(double lat, double lon) {
    for (const City& c : CITIES)
        if (inside(c.area, lat, lon)) return &c;
    return nullptr;
}

// The city of a network's place (Config.h Place), or nullptr - set, approved or only looked up alike. The one
// rule: the clock (Location::localCustoms()) and the screen simulator's stand-in both ask here (2026-12-12: the
// stand-in's own copy still asked for an approved place after the clock stopped).
template <class PlaceT> inline const City* cityOf(const PlaceT& p) { return p.set ? cityAt(p.lat, p.lon) : nullptr; }

}  // namespace LocalCustoms
