const LANGUAGES = { en: "English", es: "Spanish", sv: "Swedish" };

const PROFILES = [
  {
    id: "family",
    name: "Family",
    rules: [
      { lang: "en", need: "required", when: "always" },
      { lang: "es", need: "required", when: "always", choices: ["es-419", "es-ES", "es"] },
      { lang: "sv", need: "required", when: "not-audio" },
    ],
  },
  {
    id: "kids",
    name: "Kids",
    rules: [
      { lang: "es", need: "required", when: "always", choices: ["es-419"] },
      { lang: "sv", need: "required", when: "always" },
    ],
  },
  { id: "english", name: "English only", rules: [{ lang: "en", need: "required", when: "always" }] },
];

const VARIANTS = {
  "es-419": "Latin American Spanish",
  "es-ES": "European Spanish",
  es: "Spanish, region unknown",
};

function random(seed) {
  return () => {
    seed = (seed + 0x6d2b79f5) | 0;
    let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

const KNOWN_MOVIES = [
  ["Die Hard", 1988, 132], ["The Matrix", 1999, 136], ["Dune: Part Two", 2024, 166], ["Alien", 1979, 117],
  ["Let the Right One In", 2008, 114, "sv"], ["Pan's Labyrinth", 2006, 118, "es"], ["Heat", 1995, 170],
  ["Paddington 2", 2017, 104], ["The Fall Guy", 2024, 126], ["Arrival", 2016, 116], ["Roma", 2018, 135, "es"],
  ["Spirited Away", 2001, 125, "ja"], ["The Seventh Seal", 1957, 96, "sv"], ["Mad Max: Fury Road", 2015, 120],
  ["Parasite", 2019, 132, "ko"], ["Fargo", 1996, 98], ["Knives Out", 2019, 130], ["Blade Runner", 1982, 117],
  ["Coco", 2017, 105], ["Jaws", 1975, 124], ["The Thing", 1982, 109], ["Amélie", 2001, 122, "fr"],
  ["Ratatouille", 2007, 111], ["No Country for Old Men", 2007, 122], ["Sicario", 2015, 121], ["Up", 2009, 96],
  ["Children of Men", 2006, 109], ["A Man Called Ove", 2015, 116, "sv"], ["Gravity", 2013, 91], ["Rear Window", 1954, 112],
];
const KNOWN_SERIES = [
  ["Breaking Bad", 2008, [7, 13, 13, 13, 16]], ["The Expanse", 2015, [10, 13, 13, 10, 10, 6]],
  ["The Bridge", 2011, [10, 10, 10, 8], "sv"], ["Severance", 2022, [9, 10]], ["The Wire", 2002, [13, 12, 12, 13, 10]],
  ["Slow Horses", 2022, [6, 6, 6, 6]], ["Bluey", 2018, [52, 52, 50]], ["Chernobyl", 2019, [5]],
  ["Only Murders in the Building", 2021, [10, 10, 10, 10]], ["Fleabag", 2016, [6, 6]],
  ["Money Heist", 2017, [13, 9, 8, 8, 10], "es"], ["Station Eleven", 2021, [10]],
];
const FIRST = "Northern Silent Winter River Midnight Paper Second Hollow Copper Distant Glass Open Lost Summer Harbor Quiet Burning Last Broken Outer".split(" ");
const LAST = "Road Signal City Witness Garden Station Letters Coast Season Mirror Hours Crossing Orchard Company Hotel Parade Bridge Island Room Weather".split(" ");

const LIBRARY = (() => {
  const next = random(1988);
  const pick = (list) => list[Math.floor(next() * list.length)];
  const track = (quality) => {
    if (next() < 0.012) return "u";
    if (next() > quality) return "m";
    const kind = next();
    return kind < 0.5 ? "e" : kind < 0.93 ? "x" : "b";
  };
  const tracks = (quality, audio) => ({
    en: track(audio === "sv" || audio === "es" ? quality * 0.9 : 0.955),
    es: audio === "es" ? track(0.97) : track(quality),
    sv: audio === "sv" ? track(0.8) : track(quality * 0.8),
    variant: next() < 0.55 ? "es-419" : next() < 0.6 ? "es-ES" : "es",
  });
  const profile = (index) => (index < 12 ? "family" : next() < 0.82 ? "family" : next() < 0.55 ? "english" : "kids");
  const name = (index) => `${FIRST[index % 20]} ${LAST[Math.floor(index / 20) % 20]}${index >= 400 ? ` ${2 + Math.floor(index / 400)}` : ""}`;

  const movies = [];
  for (let i = 0; i < 1650; i++) {
    const [title, year, minutes, audio] = KNOWN_MOVIES[i] ?? [name((i * 37) % 1650), 1960 + Math.floor(next() ** 0.6 * 65), 82 + Math.floor(next() * 70)];
    movies.push({ id: `m${i}`, kind: "movie", title, year, minutes, audio: audio ?? "en", profile: profile(i), have: tracks(0.72 + next() * 0.28, audio) });
  }
  movies[0].have = { en: "e", es: "m", sv: "x", variant: "es-419" };

  const series = [];
  let count = 0;
  for (let i = 0; count < 49000; i++) {
    const known = KNOWN_SERIES[i];
    const seasons = known?.[2] ?? Array.from({ length: 1 + Math.floor(next() ** 1.7 * 11) }, () => pick([6, 8, 10, 10, 12, 13, 22, 22, 24]));
    const show = { id: `s${i}`, kind: "series", title: known?.[0] ?? `${name((i * 53 + 7) % 800)}`, year: known?.[1] ?? 1985 + Math.floor(next() * 39), audio: known?.[3] ?? "en", profile: profile(i), episodes: [] };
    const base = 0.68 + next() * 0.3;
    seasons.forEach((episodes, season) => {
      const quality = Math.min(0.99, Math.max(0.35, base + (next() - 0.6) * 0.4));
      for (let number = 1; number <= episodes && count < 49000; number++, count++) {
        show.episodes.push({ id: `${show.id}-${season + 1}-${number}`, season: season + 1, number, have: tracks(quality, show.audio) });
      }
    });
    series.push(show);
  }

  const recent = { "Dune: Part Two": ["sv", "x"], "The Fall Guy": ["es", "x"], Fargo: ["es", "x"], Heat: ["sv", "m"] };
  for (const movie of movies.slice(0, KNOWN_MOVIES.length)) {
    if (!recent[movie.title]) continue;
    movie.profile = "family";
    movie.have[recent[movie.title][0]] = recent[movie.title][1];
  }
  const episode = (title, season, number) => series.find((show) => show.title === title).episodes.find((each) => each.season === season && each.number === number);
  episode("The Expanse", 4, 6).have.es = "x";
  episode("Only Murders in the Building", 3, 1).have.sv = "m";
  episode("Only Murders in the Building", 3, 2).have.sv = "m";
  return { movies, series };
})();

const PROVIDERS = [
  { name: "OpenSubtitles.com", languages: "English, Spanish, Swedish", state: "Ready", allowance: "17 of 20 left today", offered: 412, kept: 371, synced: 38 },
  { name: "SubDL", languages: "English, Spanish, Swedish", state: "Daily limit used", allowance: "Tries again at 02:00", offered: 268, kept: 214, synced: 51, waiting: true },
  { name: "SubVault", languages: "English, Spanish", state: "Ready", allowance: "No limit stated", offered: 143, kept: 97, synced: 12 },
  { name: "Subtis", languages: "Latin American Spanish, movies only", state: "Ready", allowance: "No limit stated", offered: 88, kept: 83, synced: 2 },
];

const CANDIDATES = [
  { id: 1, provider: "Subtis", release: "Die.Hard.1988.1080p.BluRay.x264-GROUP", variant: "es-419", score: 96, hearing: "No", format: "SRT", reasons: [["Same release name", true], ["Title and year", true], ["Running time within 1 second", true]] },
  { id: 2, provider: "OpenSubtitles.com", release: "Die.Hard.1988.REMASTERED.1080p.BluRay", variant: "es-419", score: 88, hearing: "No", format: "SRT", reasons: [["Different release of the same source", null], ["Title and year", true], ["Running time within 1 second", true]] },
  { id: 3, provider: "OpenSubtitles.com", release: "Die Hard (1988) DVDRip", variant: "es-ES", score: 71, hearing: "Not stated", format: "SRT", reasons: [["DVD release, your file is Blu-ray", false], ["Title and year", true], ["Running time not stated", null]] },
  { id: 4, provider: "SubVault", release: "Die Hard Spanish", variant: "es", score: 58, hearing: "Not stated", format: "SRT", reasons: [["No release name", null], ["Title and year", true], ["Running time not stated", null]] },
];

const SCANS = [
  { folder: "/media/movies", kind: "Movies", files: 1650, state: "Up to date", last: "Today 04:12", took: "3 min", changes: "4 new, 1 replaced" },
  { folder: "/media/series", kind: "Series", files: 49000, state: "Scanning", last: "Yesterday 04:15", took: "41 min", changes: "112 new, 9 replaced" },
  { folder: "/media/archive", kind: "Movies", files: 0, state: "Unavailable", last: "Dec 19, 04:11", took: "", changes: "The folder is empty. Its disk may not be mounted, so nothing was removed" },
];

const HISTORY = [
  ["14:28", "Dune: Part Two", "Swedish added from OpenSubtitles.com", "Moved 1.8 s to match the audio"],
  ["14:17", "The Expanse, season 4 episode 6", "Spanish replaced", "Better release match. The old file is kept"],
  ["13:54", "The Fall Guy", "Spanish added from Subtis", "Already in sync"],
  ["13:41", "Only Murders in the Building, season 3 episode 2", "Nothing found in Swedish", "4 providers answered"],
  ["13:40", "Only Murders in the Building, season 3 episode 1", "Swedish search could not finish", "SubDL has used its daily limit"],
  ["12:06", "Fargo", "File renamed", "Fargo.srt was Spanish, now Fargo.es.srt"],
  ["11:52", "Heat", "Swedish refused", "Did not match the audio, so it was not saved"],
];
