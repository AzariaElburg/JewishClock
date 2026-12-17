// Every date, from Hebcal's own date library (offline - sim/hebcal_check/install.py puts it outside the project),
// for sim/test_own_calculations_vs_hebcal.cpp (the user, 2026-12-12: "each and every date in any possible acceptable
// format should always be shown at the correct date in every year" - "low cost for big reassurance"):
//   hebrewYears   - the first day of every month of HEBREW_FIRST..HEBREW_LAST (every day of 600 years, by its month)
//   anniversaries - every day of every month of ORIGINAL_FIRST..ORIGINAL_LAST, as a birthday ("b") and a yahrzeit ("y"),
//                   in every year TARGET_FIRST..TARGET_LAST (Hebcal's getBirthdayHD / getYahrzeitHD)
//   noYear        - the same for an event saved without its year, by the clock's rule for what such a date means
//                   (decided 2026-12-12; JewishDateEngine.cpp resolveBirthdayOrAnniversary / resolveYahrzeit):
//                   Adar B -> a leap year's; 30 Adar -> a leap year's Adar A; any other Adar -> a common year's;
//                   30 Cheshvan / 30 Kislev birthday -> a year that has it. (A yahrzeit on 30 Cheshvan / Kislev
//                   depends on its first anniversary: without a year there is nothing to compare - left out.)
// Months in the clock's numbering (1 Tishrei .. 6 Adar / Adar A, 7 Nisan .. 12 Elul, 13 Adar B).
//
//   node sim/hebcal_dates.mjs <hebcal_node folder> <out.json>
import { readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';

const [, , nodeDir, outPath] = process.argv;
const lib = join(nodeDir, 'node_modules', '@hebcal', 'hdate');
const { HDate, getBirthdayHD, getYahrzeitHD } = await import(pathToFileURL(join(lib, 'dist', 'esm', 'index.js')).href);
const version = JSON.parse(readFileSync(join(lib, 'package.json'), 'utf8')).version;

const HEBREW_FIRST = 5600, HEBREW_LAST = 6200;
const ORIGINAL_FIRST = 5781, ORIGINAL_LAST = 5800;
const TARGET_FIRST = 5801, TARGET_LAST = 5830;
const NO_YEAR_TARGET_FIRST = 5785;

const ours = (hm) => (hm >= 7 && hm <= 11) ? hm - 6 : hm === 12 ? 6 : hm === 13 ? 13 : hm + 6;
const hebcal = (m) => (m >= 1 && m <= 5) ? m + 6 : m === 6 ? 12 : m === 13 ? 13 : m - 6;
const iso = (d) => d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
// The months of a year in their order (Tishrei first), Hebcal's numbers
const monthsOf = (y) => {
  const n = HDate.monthsInYear(y), list = [];
  for (let m = 7; m <= n; m++) list.push(m);
  for (let m = 1; m <= 6; m++) list.push(m);
  return list;
};

const hebrewYears = {};
for (let y = HEBREW_FIRST; y <= HEBREW_LAST; y++) {
  hebrewYears[y] = monthsOf(y).map((m) => [ours(m), iso(new HDate(1, m, y).greg())]);
}

const results = (fn, orig, first, last) => {
  const out = [];
  for (let t = first; t <= last; t++) {
    const r = fn(t, orig);
    out.push(r ? ours(r.mm) + '.' + r.dd : '-');
  }
  return out.join(',');
};

const anniversaries = [];
for (let y = ORIGINAL_FIRST; y <= ORIGINAL_LAST; y++) {
  for (const m of monthsOf(y)) {
    const days = HDate.daysInMonth(m, y);
    for (let d = 1; d <= days; d++) {
      const orig = { yy: y, mm: m, dd: d };
      anniversaries.push({ type: 'b', oy: y, m: ours(m), d, r: results(getBirthdayHD, orig, TARGET_FIRST, TARGET_LAST) });
      anniversaries.push({ type: 'y', oy: y, m: ours(m), d, r: results(getYahrzeitHD, orig, TARGET_FIRST, TARGET_LAST) });
    }
  }
}

// The year an event without one is taken from: the latest before the targets with what the rule needs
// (within 30 years - every kind of year comes round in that; none = a day no year has, 30 Tevet...).
const yearWhere = (ok) => { for (let y = NO_YEAR_TARGET_FIRST - 1; y > NO_YEAR_TARGET_FIRST - 30; y--) if (ok(y)) return y; return 0; };
const noYear = [];
for (let m = 1; m <= 13; m++) {
  for (let d = 1; d <= 30; d++) {
    for (const type of ['b', 'y']) {
      let y;
      if (m === 13) y = yearWhere((x) => HDate.isLeapYear(x));
      else if (m === 6) y = yearWhere((x) => HDate.isLeapYear(x) === (d === 30));
      else if (d === 30 && (m === 2 || m === 3)) {
        if (type === 'y') continue;
        y = yearWhere((x) => HDate.daysInMonth(hebcal(m), x) === 30);
      } else y = yearWhere((x) => d <= HDate.daysInMonth(hebcal(m), x));
      if (!y || d > HDate.daysInMonth(hebcal(m), y)) continue;   // a day no year has (30 Tevet, 30 Adar B...)
      const fn = type === 'b' ? getBirthdayHD : getYahrzeitHD;
      noYear.push({ type, m, d, oy: y, r: results(fn, { yy: y, mm: hebcal(m), dd: d }, NO_YEAR_TARGET_FIRST, TARGET_LAST) });
    }
  }
}
// Adar A by name without a year (the clock's isAdarI, 2026-12-12): a leap year's first Adar
for (let d = 1; d <= 30; d++) {
  for (const type of ['b', 'y']) {
    const y = yearWhere((x) => HDate.isLeapYear(x));
    const fn = type === 'b' ? getBirthdayHD : getYahrzeitHD;
    noYear.push({ type, m: 6, d, adarA: true, oy: y, r: results(fn, { yy: y, mm: hebcal(6), dd: d }, NO_YEAR_TARGET_FIRST, TARGET_LAST) });
  }
}

writeFileSync(outPath, JSON.stringify({
  library: '@hebcal/hdate ' + version, hebrewYears,
  targets: [TARGET_FIRST, TARGET_LAST], anniversaries,
  noYearTargets: [NO_YEAR_TARGET_FIRST, TARGET_LAST], noYear,
}));
console.log('Hebcal ' + version + ': ' + Object.keys(hebrewYears).length + ' years, ' + anniversaries.length + ' anniversaries, ' + noYear.length + ' without a year');
