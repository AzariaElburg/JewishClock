#include "Tunables.h"
#include <string.h>
#include <math.h>

namespace Tunables {

// Constant-initialised (zero) before any constructor runs, so registering from
// other files' static objects is safe whatever their order.
static Entry* s_head = nullptr;

void add(Entry* e) noexcept {
    e->next = s_head;
    s_head = e;
}

void toJson(JsonDocument& doc) {
    for (Entry* e = s_head; e; e = e->next) {
        if (!doc[e->name].isNull()) {
            doc["duplicates"].add(e->name);
            continue;
        }
        // A whole number goes out as one (2026-11-30): ArduinoJson writes a double with 9 significant
        // digits - a tunable of 10+ digits (ms of a couple of weeks) would reach the tests rounded.
        if (e->text) doc[e->name] = e->text;
        else if (e->number == floor(e->number) && fabs(e->number) < 9.0e15) doc[e->name] = (long long)e->number;
        else doc[e->name] = e->number;
    }
}

double number(const char* name) {
    for (Entry* e = s_head; e; e = e->next)
        if (!e->text && strcmp(e->name, name) == 0) return e->number;
    return NAN;
}

}  // namespace Tunables
