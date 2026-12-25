const $ = (selector, root = document) => root.querySelector(selector);
const main = $("#main");
const number = (value) => value.toLocaleString("en-US");
const plural = (value, one, many = `${one}s`) => `${number(value)} ${value === 1 ? one : many}`;
const STATUS = {
  e: "Embedded", x: "External", b: "Both", m: "Missing", u: "Language unknown", n: "Not needed",
};
const PER_PAGE = 25;
const LANGS = Object.keys(LANGUAGES);

let route = { path: ["overview"], query: {} };
let draft = null;

const allTitles = [...LIBRARY.movies, ...LIBRARY.series];
const titleById = new Map(allTitles.map((title) => [title.id, title]));
const items = (title) => title.episodes ?? [title];
const profileOf = (title, profiles = PROFILES) => profiles.find((profile) => profile.id === title.profile);

function status(item, title, lang, profiles = PROFILES) {
  const rule = profileOf(title, profiles).rules.find((each) => each.lang === lang);
  if (!rule || rule.need !== "required" || (rule.when === "not-audio" && title.audio === lang)) return "n";
  const have = item.have[lang];
  const wrongVariant = rule.choices && "exb".includes(have) && !rule.choices.includes(item.have.variant);
  return wrongVariant ? "m" : have;
}

function tally(titles, lang, profiles) {
  const counts = { e: 0, x: 0, m: 0, u: 0, n: 0 };
  for (const title of titles) {
    for (const item of items(title)) {
      const found = status(item, title, lang, profiles);
      counts[found === "b" ? "e" : found]++;
    }
  }
  counts.total = counts.e + counts.x + counts.m + counts.u;
  counts.have = counts.e + counts.x;
  counts.percent = counts.total ? Math.floor((counts.have / counts.total) * 100) : null;
  return counts;
}

const percent = (counts) => (counts.percent === null ? "None needed" : `${counts.percent}%`);
const inScope = ({ kind = "all", profile = "all" }) =>
  allTitles.filter((title) => (kind === "all" || title.kind === kind) && (profile === "all" || title.profile === profile));

function link(path, query = {}) {
  const text = new URLSearchParams(Object.entries(query).filter(([, value]) => value !== undefined && value !== "")).toString();
  return `#${path}${text ? `?${text}` : ""}`;
}
const withQuery = (changes) => link(route.path.join("/"), { ...route.query, ...changes });

const select = (name, value, options, label) => `
  <label class="field"><span>${label}</span><select id="q-${name}" data-query="${name}">
  ${options.map(([key, text]) => `<option value="${key}" ${key === value ? "selected" : ""}>${text}</option>`).join("")}
  </select></label>`;
const tabs = (list, current, label) => `
  <nav class="tabs" aria-label="${label}">${list.map(([href, text, key, count]) => `
  <a href="${href}" ${key === current ? 'aria-current="page"' : ""}>${text}${count === undefined ? "" : ` <span class="count">${number(count)}</span>`}</a>`).join("")}</nav>`;
const profileOptions = [["all", "All profiles"], ...PROFILES.map(({ id, name }) => [id, name])];
const kindOptions = [["all", "Movies and series"], ["movie", "Movies"], ["series", "Series"]];

const mark = (state, text) => `<span class="mark s-${state}"><i aria-hidden="true"></i>${text ?? STATUS[state]}</span>`;
const legend = (states) => `<div class="legend">${states.map((state) => mark(state)).join("")}</div>`;

function overview({ kind = "all", profile = "all", days = "30" }) {
  const titles = inScope({ kind, profile });
  const movies = titles.filter((title) => title.kind === "movie");
  const series = titles.filter((title) => title.kind === "series");
  const counts = Object.fromEntries(LANGS.map((lang) => [lang, tally(titles, lang)]));
  const unknown = LANGS.reduce((sum, lang) => sum + counts[lang].u, 0);
  const target = kind === "movie" ? "movie" : "series";
  return `
  <div class="head">
    <h1>Overview</h1>
    <div class="controls">${select("kind", kind, kindOptions, "Show")}${select("profile", profile, profileOptions, "Profile")}
    <button type="button" data-act="scan">Scan now</button></div>
  </div>
  <div class="split">
    <section aria-labelledby="by-language">
      <div class="section-head"><h2 id="by-language">Coverage by language</h2>${legend(["e", "x", "m", "u"])}</div>
      ${LANGS.map((lang) => {
        const count = counts[lang];
        const parts = kind === "all" ? [["Movies", tally(movies, lang)], ["Series", tally(series, lang)]] : [];
        return `
        <div class="language">
          <div class="figure"><h3>${LANGUAGES[lang]}</h3><strong>${percent(count)}</strong></div>
          <div>
            <div class="stack">${["e", "x", "m", "u"].filter((state) => count[state]).map((state) => `
              <a class="s-${state}" style="flex-grow:${count[state]}" href="${link("library", { kind: target, lang, show: state, profile })}"
                 aria-label="${LANGUAGES[lang]}, ${STATUS[state].toLowerCase()}: ${number(count[state])}" title="${STATUS[state]}: ${number(count[state])}">
              ${state !== "m" && count[state] / count.total > 0.06 ? `<span>${number(count[state])}</span>` : ""}</a>`).join("")}</div>
            <p class="under">${parts.map(([text, part]) => `<span>${text} ${percent(part)}</span>`).join("")}
              <a class="need" href="${link("library", { kind: target, lang, show: "m", profile })}">${number(count.m)} missing</a></p>
          </div>
        </div>`;
      }).join("")}
    </section>
    <aside aria-labelledby="attention">
      <h2 id="attention">Needs a look</h2>
      <ul class="lines">
        <li><a href="#settings/libraries"><b>1 folder is unavailable</b><span>/media/archive looks empty. Nothing was removed.</span></a></li>
        <li><a href="${link("library", { kind: target, show: "u", profile })}"><b>${plural(unknown, "subtitle")} in an unknown language</b><span>Too short or too mixed to recognize.</span></a></li>
        <li><a href="#activity/history"><b>10 replaced videos</b><span>Their subtitles may no longer fit.</span></a></li>
        <li><a href="#activity/providers"><b>SubDL has used its daily limit</b><span>Searches continue at 02:00.</span></a></li>
      </ul>
    </aside>
  </div>
  <div class="split">
    <section aria-labelledby="history">
      <div class="section-head"><h2 id="history">Coverage history</h2>${select("days", days, [["7", "7 days"], ["30", "30 days"], ["90", "90 days"]], "Period")}</div>
      ${historyChart(counts, Number(days))}
    </section>
    <aside aria-labelledby="now">
      <h2 id="now">Working now</h2>
      ${scanProgress()}
      <h2>Recent</h2>
      <ul class="events">${HISTORY.slice(0, 4).map(([time, title, what]) => `<li><time>${time}</time><div><b>${title}</b><span>${what}</span></div></li>`).join("")}</ul>
      <a href="#activity/history">All history</a>
    </aside>
  </div>`;
}

function scanProgress() {
  const done = 33420;
  return `<div class="progress"><div><b>Scanning /media/series</b><span>${number(done)} of 49,000 files</span></div>
    <progress value="${done}" max="49000" aria-label="Scan of /media/series"></progress></div>`;
}

function historyChart(counts, days) {
  const [width, height, left, right] = [988, 240, 48, 130];
  const lines = LANGS.filter((lang) => counts[lang].total).map((lang) => {
    const next = random(days + lang.charCodeAt(0));
    const now = (counts[lang].have / counts[lang].total) * 100;
    const gain = (lang === "en" ? 0.05 : lang === "es" ? 0.13 : 0.16) * days ** 0.95;
    return { lang, now, points: Array.from({ length: days + 1 }, (_, day) => (day === days ? now : now - gain * (1 - day / days) ** 1.3 - next() * 0.25)) };
  });
  const low = Math.floor(Math.min(...lines.flatMap((line) => line.points)) / 10) * 10;
  const x = (day) => left + (day / days) * (width - left - right);
  const y = (value) => 12 + ((100 - value) / (100 - low)) * (height - 42);
  const ticks = Array.from({ length: (100 - low) / 10 + 1 }, (_, index) => low + index * 10);
  const labels = [];
  for (const line of [...lines].sort((a, b) => b.now - a.now)) labels.push({ ...line, y: Math.max(y(line.now), (labels.at(-1)?.y ?? -99) + 20) });
  return `<div class="chart"><svg viewBox="0 0 ${width} ${height}" role="img" aria-label="${lines.map((line) => `${LANGUAGES[line.lang]} went from ${Math.floor(line.points[0])}% to ${Math.floor(line.now)}%`).join(", ")}">
    ${ticks.map((tick) => `<line class="grid" x1="${left}" x2="${width - right}" y1="${y(tick)}" y2="${y(tick)}"/><text x="${left - 8}" y="${y(tick) + 4}" text-anchor="end">${tick}%</text>`).join("")}
    ${lines.map((line) => `<polyline points="${line.points.map((value, day) => `${x(day).toFixed(1)},${y(value).toFixed(1)}`).join(" ")}"/>`).join("")}
    ${labels.map((line) => `<text class="name" x="${width - right + 10}" y="${line.y + 5}">${LANGUAGES[line.lang]} ${Math.floor(line.now)}%</text>`).join("")}
    <text x="${left}" y="${height - 6}">${days} days ago</text><text x="${width - right}" y="${height - 6}" text-anchor="end">Today</text>
  </svg></div>`;
}

const SHOW = [["all", "All"], ["m", "Missing"], ["u", "Language unknown"], ["e", "Embedded"], ["x", "External"]];

function matches(title, show, lang) {
  if (show === "all") return true;
  const langs = lang === "any" ? LANGS : [lang];
  return items(title).some((item) => langs.some((each) => {
    const found = status(item, title, each);
    return found === show || (found === "b" && show === "e");
  }));
}

function library({ kind = "movie", show = "all", lang = "any", profile = "all", page = "1", selected }) {
  const found = Object.fromEntries(["movie", "series"].map((each) => [each, inScope({ kind: each, profile }).filter((title) => matches(title, show, lang))]));
  const list = found[kind];
  const pages = Math.max(1, Math.ceil(list.length / PER_PAGE));
  const current = Math.min(Number(page), pages);
  const rows = list.slice((current - 1) * PER_PAGE, current * PER_PAGE);
  const chosen = rows.find((title) => title.id === selected) ?? rows[0];
  return `
  <div class="head"><h1>Library</h1>
    <div class="controls">${select("show", show, SHOW, "Subtitles")}${select("lang", lang, [["any", "Any language"], ...Object.entries(LANGUAGES)], "Language")}${select("profile", profile, profileOptions, "Profile")}</div></div>
  ${tabs(["movie", "series"].map((each) => [withQuery({ kind: each, page: "", selected: "" }), each === "movie" ? "Movies" : "Series", each, found[each].length]), kind, "Media type")}
  ${rows.length ? `<div class="split library"><section>
    <table class="titles"><thead><tr><th scope="col">Title</th>${LANGS.map((each) => `<th scope="col">${LANGUAGES[each]}</th>`).join("")}<th scope="col" class="wide">Profile</th></tr></thead>
    <tbody>${rows.map((title) => `
      <tr data-select="${title.id}" ${title === chosen ? 'aria-selected="true"' : ""}><th scope="row"><a href="#title/${title.id}">${title.title}</a> <span class="quiet">${title.year}</span></th>
      ${LANGS.map((each) => `<td>${title.kind === "movie" ? movieCell(title, each) : seriesCell(title, each)}</td>`).join("")}
      <td class="wide quiet">${profileOf(title).name}</td></tr>`).join("")}</tbody></table>
    ${pager(current, pages, list.length)}
  </section><aside class="inspector">${inspector(chosen)}</aside></div>`
    : `<p class="empty">Nothing here matches. <a href="${link("library", { kind })}">Show everything</a></p>`}`;
}

const movieCell = (title, lang) => mark(status(title, title, lang));

function seriesCell(title, lang) {
  const count = tally([title], lang);
  if (!count.total) return mark("n");
  return count.m || count.u ? `<span class="${count.m ? "need" : ""}">${count.have} of ${count.total}</span>` : mark(count.e >= count.x ? "e" : "x", `All ${count.total}`);
}

const pager = (current, pages, total) => `<div class="pager"><span>${number(total)} titles</span><span>
  ${current > 1 ? `<a href="${withQuery({ page: current - 1 })}">Previous</a>` : ""} Page ${current} of ${number(pages)}
  ${current < pages ? `<a href="${withQuery({ page: current + 1 })}">Next</a>` : ""}</span></div>`;

const path = (title) => (title.kind === "movie" ? `/media/movies/${title.title} (${title.year})/${title.title} (${title.year}) Bluray-1080p.mkv` : `/media/series/${title.title}`).replace(/:/g, "");

function inspector(title) {
  const missing = LANGS.filter((lang) => tally([title], lang).m);
  return `<h2><a href="#title/${title.id}">${title.title}</a></h2>
    <p class="quiet">${title.year}, ${title.kind === "movie" ? `${title.minutes} min` : plural(items(title).length, "episode")}, ${LANGUAGES[title.audio] ?? "other"} audio</p>
    <dl class="tracks">${LANGS.map((lang) => `<dt>${LANGUAGES[lang]}</dt><dd>${title.kind === "movie" ? movieCell(title, lang) : seriesCell(title, lang)}</dd>`).join("")}</dl>
    ${missing.length ? `<a class="button primary" href="${title.kind === "movie" ? `#find/${title.id}/${missing[0]}` : `#title/${title.id}`}">${title.kind === "movie" ? `Find ${LANGUAGES[missing[0]]}` : "Show missing episodes"}</a>` : ""}
    <h3>${title.kind === "movie" ? "File" : "Folder"}</h3><p class="path">${path(title)}</p>`;
}

function speech(title) {
  const next = random(Number(title.id.slice(1)) + 7);
  const cues = [];
  for (let at = 40; at < title.minutes * 60 - 260; ) {
    for (let left = 2 + Math.floor(next() * 22); left; left--) {
      const length = 0.9 + next() * 2.8;
      cues.push([at, length]);
      at += length + 0.2 + next() * 1.6;
    }
    at += 4 + next() ** 3 * 190;
  }
  return cues;
}

const lane = (cues, seconds, state) => `<svg class="lane s-${state}" viewBox="0 0 ${seconds} 10" preserveAspectRatio="none" aria-hidden="true">
  <path d="${cues.map(([at, length]) => `M${at.toFixed(1)} 0h${length.toFixed(1)}v10h-${length.toFixed(1)}z`).join("")}"/></svg>`;
const clock = (minutes) => `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;

function titlePage(id, query) {
  const title = titleById.get(id);
  if (!title) return `<p class="empty">This title is not in the library. <a href="#library">Open the library</a></p>`;
  const head = `<div class="head"><div><h1>${title.title}</h1><p class="quiet">${title.year}, ${title.kind === "movie" ? `${title.minutes} min` : `${plural(items(title).at(-1).season, "season")}, ${plural(items(title).length, "episode")}`}</p></div>
    <div class="controls"><span class="quiet">Profile</span><a href="#profiles/${title.profile}">${profileOf(title).name}</a></div></div>`;
  return head + (title.kind === "movie" ? movieDetails(title) : seriesDetails(title, query));
}

function movieDetails(title) {
  const cues = speech(title);
  const seconds = title.minutes * 60;
  const states = LANGS.map((lang) => [lang, status(title, title, lang)]);
  const missing = states.filter(([, state]) => state === "m");
  const hours = Array.from({ length: Math.floor(title.minutes / 30) + 1 }, (_, index) => index * 30);
  const name = path(title).split("/").at(-1);
  return `
  <section class="lanes" aria-label="Subtitles along the running time">
    ${states.map(([lang, state], index) => `<div class="lane-row"><div class="lane-name"><b>${LANGUAGES[lang]}</b>${mark(state)}</div>
      ${state === "m" ? `<a class="hole" href="#find/${title.id}/${lang}">Find ${LANGUAGES[lang]}</a>`
        : state === "n" ? `<div class="hole none">Not needed: the audio is ${LANGUAGES[title.audio] ?? "another language"} or the profile does not ask for it</div>`
        : lane(cues.filter((_, cue) => (cue * (index + 3)) % 17), seconds, state)}</div>`).join("")}
    <div class="lane-row axis"><span></span><div>${hours.map((minutes) => `<span style="left:${(minutes / title.minutes) * 100}%">${clock(minutes)}</span>`).join("")}</div></div>
  </section>
  <div class="split">
    <section><h2>Subtitles in and beside the file</h2>
      <table><thead><tr><th scope="col">Language</th><th scope="col">Where</th><th scope="col">Format</th><th scope="col">Lines</th><th scope="col" class="wide">Language known from</th></tr></thead><tbody>
      ${states.filter(([, state]) => !"mn".includes(state)).map(([lang, state], index) => `<tr><th scope="row">${state === "u" ? "Unknown" : lang === "es" ? VARIANTS[title.have.variant] : LANGUAGES[lang]}</th>
        <td>${mark(state === "u" ? "x" : state)}</td><td>${state === "e" ? "PGS, picture" : "SRT, text"}</td><td>${number(cues.length - index * 11)}</td><td class="wide quiet">${state === "e" ? "Track label" : state === "u" ? "Too short to tell" : "Text and file name agree"}</td></tr>`).join("")
        || '<tr><td colspan="5" class="quiet">No subtitles yet.</td></tr>'}</tbody></table>
    </section>
    <aside>
      ${missing.length ? `<h2>Missing</h2><ul class="lines">${missing.map(([lang]) => `<li><a href="#find/${title.id}/${lang}"><b>${LANGUAGES[lang]}</b><span>Not searched yet</span></a></li>`).join("")}</ul>` : "<h2>Complete</h2><p>Everything the profile asks for is here.</p>"}
      <h2>File</h2><p class="path">${name}</p>
      <dl class="facts"><dt>Folder</dt><dd class="path">${path(title).replace(`/${name}`, "")}</dd><dt>Audio</dt><dd>${LANGUAGES[title.audio] ?? "Other language"}</dd><dt>Found by</dt><dd>Folder scan</dd><dt>Last read</dt><dd>Today 04:12</dd></dl>
    </aside>
  </div>`;
}

const cell = (title, episode, lang) => {
  const state = status(episode, title, lang);
  return `<button type="button" class="cell s-${state}" data-cell="${title.id}|${episode.id}|${lang}" aria-label="Season ${episode.season} episode ${episode.number}, ${LANGUAGES[lang]}: ${STATUS[state].toLowerCase()}"></button>`;
};
const seasonsOf = (title) => Map.groupBy(title.episodes, (episode) => episode.season);

function seriesDetails(title) {
  return `${legend(["e", "x", "b", "m", "u", "n"])}<div class="seasons">
  ${[...seasonsOf(title)].map(([season, episodes]) => {
    const part = { ...title, episodes };
    const missing = LANGS.map((lang) => [lang, tally([part], lang).m]).filter(([, count]) => count);
    return `<section class="season"><div class="section-head"><h2>Season ${season}</h2><p>${missing.length ? missing.map(([lang, count]) => `<span class="need">${count} ${LANGUAGES[lang]} missing</span>`).join(" ") : '<span class="quiet">Complete</span>'}</p></div>
      <div class="matrix">${LANGS.map((lang) => `<span class="lane-name">${LANGUAGES[lang]}</span><div class="cells">${episodes.map((episode) => cell(title, episode, lang)).join("")}</div>`).join("")}</div></section>`;
  }).join("")}</div>`;
}

function coverage({ kind = "series", lang = "es", gaps = "all", page = "1" }) {
  const head = `<div class="head"><h1>Coverage</h1><div class="controls">${select("lang", lang, Object.entries(LANGUAGES), "Language")}
    ${kind === "series" ? select("gaps", gaps, [["all", "All series"], ["yes", "With missing episodes"]], "Show") : ""}</div></div>
    ${tabs([[link("coverage", { lang, kind: "series" }), "Series", "series"], [link("coverage", { lang, kind: "movie" }), "Movies", "movie"]], kind, "Media type")}
    <div class="section-head"><p class="quiet">One square is one ${kind === "series" ? "episode" : "movie"}</p>${legend(["e", "x", "b", "m", "u", "n"])}</div>`;
  if (kind === "movie") {
    const decades = [...Map.groupBy(LIBRARY.movies, (movie) => Math.floor(movie.year / 10) * 10)].sort(([a], [b]) => b - a);
    return `${head}<div class="atlas">${decades.map(([decade, movies]) => `<div class="show"><div class="show-name"><b>${decade}s</b><span>${plural(movies.length, "movie")}</span></div>
      <div class="cells">${movies.map((movie) => {
        const state = status(movie, movie, lang);
        return `<a class="cell s-${state}" href="#title/${movie.id}" title="${movie.title}" aria-label="${movie.title}: ${STATUS[state].toLowerCase()}"></a>`;
      }).join("")}</div><strong>${percent(tally(movies, lang))}</strong></div>`).join("")}</div>`;
  }
  const list = LIBRARY.series.map((title) => [title, tally([title], lang)]).filter(([, count]) => gaps === "all" || count.m);
  const pages = Math.max(1, Math.ceil(list.length / 12));
  const current = Math.min(Number(page), pages);
  return `${head}<div class="atlas">${list.slice((current - 1) * 12, current * 12).map(([title, count]) => `
    <div class="show"><div class="show-name"><b><a href="#title/${title.id}">${title.title}</a></b><span>${title.year}</span></div>
      <div class="runs">${[...seasonsOf(title)].map(([season, episodes]) => `<div class="run"><span>${season}</span><div class="cells">${episodes.map((episode) => cell(title, episode, lang)).join("")}</div></div>`).join("")}</div>
      <strong>${percent(count)}</strong></div>`).join("")}</div>${pager(current, pages, list.length)}`;
}

function candidatesFor(title, lang) {
  const dotted = title.title.replace(/[^\w]+/g, ".");
  return CANDIDATES.filter((each) => lang === "es" || each.provider !== "Subtis").map((each) => ({
    ...each,
    release: each.release.replace("Die.Hard", dotted).replace("Die Hard", title.title).replace("1988", title.year).replace("Spanish", LANGUAGES[lang]),
    variant: lang === "es" ? VARIANTS[each.variant] : LANGUAGES[lang],
    code: each.variant,
  }));
}

const breakable = (release) => release.replace(/\./g, ".<wbr>");

const SYNC = {
  1: { shift: 0, text: "In sync", detail: "The subtitle already matches the audio. Its times stay as they are." },
  2: { shift: 2.4, text: "2.4 seconds late, corrected", detail: "Every line moves 2.4 seconds earlier. The text does not change." },
  3: { shift: -3.1, text: "3.1 seconds early, corrected", detail: "Every line moves 3.1 seconds later. The text does not change." },
  4: { refused: true, shift: 0, text: "Does not match the audio", detail: "This is probably a subtitle for another cut. It was not saved." },
};

function findPage(id, lang, { pick, checked, episode }) {
  const title = titleById.get(id);
  const item = episode ? title.episodes.find((each) => each.id === episode) : title;
  const list = candidatesFor(title, lang);
  const chosen = list.find((each) => each.id === Number(pick)) ?? list[0];
  const wanted = lang === "es" ? (profileOf(title).rules.find((rule) => rule.lang === "es")?.choices ?? ["es"]).map((code) => VARIANTS[code]).join(", then ") : LANGUAGES[lang];
  return `
  <div class="head"><div><h1>${LANGUAGES[lang]} for ${title.title}</h1><p class="quiet">${episode ? `Season ${item.season} episode ${item.number}. ` : ""}Wanted: ${wanted}</p></div>
    <div class="controls"><a class="button" href="#title/${id}">Back to ${title.title}</a></div></div>
  <ul class="answers" aria-label="Provider answers">${PROVIDERS.map((provider) => {
    const count = list.filter((each) => each.provider === provider.name).length;
    const text = provider.waiting ? "daily limit used, tries again at 02:00" : count ? plural(count, "result") : lang !== "es" && provider.name === "Subtis" ? `has no ${LANGUAGES[lang]}` : "nothing found";
    return `<li ${provider.waiting ? 'class="wait"' : ""}><b>${provider.name}</b> ${text}</li>`;
  }).join("")}</ul>
  <div class="split find"><section>
    <table class="titles"><thead><tr><th scope="col">Release</th><th scope="col">Language</th><th scope="col" class="wide">Provider</th><th scope="col" class="num">Match</th></tr></thead><tbody>
    ${list.map((each) => `<tr data-pick="${each.id}" ${each === chosen ? 'aria-selected="true"' : ""}><th scope="row"><a href="${withQuery({ pick: each.id, checked: "" })}">${breakable(each.release)}</a></th><td>${each.variant}</td><td class="wide">${each.provider}</td><td class="num">${each.score}</td></tr>`).join("")}</tbody></table>
    <p class="quiet">Results under 85 are never downloaded automatically. You can still choose one here.</p>
  </section>
  <aside class="inspector"><h2>${breakable(chosen.release)}</h2><p class="quiet">${chosen.provider}, ${chosen.format}</p>
    <ul class="reasons">${chosen.reasons.map(([text, good]) => `<li class="${good ? "yes" : good === false ? "no" : "maybe"}">${text}</li>`).join("")}</ul>
    <dl class="facts"><dt>Language</dt><dd>${chosen.variant}</dd><dt>For hearing impaired</dt><dd>${chosen.hearing}</dd></dl>
    ${checked ? syncResult(title, chosen, SYNC[chosen.id], lang, episode) : `<button type="button" class="primary" data-act="check">Download and check sync</button><p class="quiet">Nothing is saved to your library yet.</p>`}
  </aside></div>`;
}

function syncResult(title, chosen, sync, lang, episode) {
  const cues = speech(title.minutes ? title : { ...title, minutes: 50 });
  const lines = cues.map(([at]) => cues.filter(([other]) => other >= at && other < at + 40).length);
  const start = cues[lines.indexOf(Math.max(...lines))][0] - 2;
  const view = cues.map(([at, length]) => [at - start, length]).filter(([at]) => at > -4 && at < 44);
  const before = sync.refused ? view.map(([at, length], index) => [at * 1.31 + ((index * 7) % 5) - 3, length]) : view.map(([at, length]) => [at + sync.shift, length]);
  const row = (name, list, state) => `<div class="sync-row"><span>${name}</span>${lane(list, 40, state)}</div>`;
  return `<div class="sync ${sync.refused ? "refused" : ""}"><h3>${sync.text}</h3>
    <div role="img" aria-label="40 seconds of speech compared with the subtitle">${row("Speech", view, "speech")}${row(sync.shift || sync.refused ? "Before" : "Subtitle", before, sync.shift || sync.refused ? "off" : "x")}${sync.shift ? row("After", view, "x") : ""}</div>
    <p>${sync.detail}</p></div>
    ${sync.refused ? `<a class="button" href="${withQuery({ pick: 1, checked: "" })}">Choose another</a>` : `<button type="button" class="primary" data-act="save" data-code="${chosen.code}" data-lang="${lang}" data-episode="${episode ?? ""}">Save beside the video</button>`}`;
}

const WHEN = [["always", "Always"], ["not-audio", "Unless it is the audio language"]];
const NEED = [["required", "Required"], ["optional", "Optional"]];

function profiles(id = "family", { tab = "rules", preview = "m0" }) {
  draft ??= structuredClone(PROFILES);
  const profile = draft.find((each) => each.id === id);
  const changed = JSON.stringify(draft) !== JSON.stringify(PROFILES);
  const title = titleById.get(preview);
  const assigned = (each) => allTitles.filter((other) => other.profile === each.id);
  const mine = assigned(profile);
  const impact = LANGS.map((lang) => [lang, tally(mine, lang).m, tally(mine, lang, draft).m]);
  return `
  <div class="head"><h1>Profiles</h1><div class="controls"><button type="button" data-act="soon">New profile</button></div></div>
  <div class="profiles"><nav class="side" aria-label="Profiles">${draft.map((each) => {
    const titles = assigned(each);
    return `<a href="#profiles/${each.id}" ${each === profile ? 'aria-current="page"' : ""}><b>${each.name}</b><span>${plural(titles.filter((other) => other.kind === "movie").length, "movie")}, ${titles.filter((other) => other.kind === "series").length} series</span></a>`;
  }).join("")}</nav>
  <section><h2>${profile.name}</h2>
    ${tabs([["rules", "Languages"], ["preferences", "Preferences"], ["assignment", "Used for"]].map(([key, text]) => [withQuery({ tab: key }), text, key]), tab, "Profile sections")}
    ${tab === "rules" ? profile.rules.map((rule, index) => ruleEditor(rule, index, profile.rules.length)).join("") + missingLanguages(profile)
      : tab === "preferences" ? preferences() : assignment(profile, mine)}
  </section>
  <aside><h2>Try it on</h2>
    <label class="field"><span class="hidden">Title</span><select id="q-preview" data-query="preview">${LIBRARY.movies.slice(0, 14).map((each) => `<option value="${each.id}" ${each === title ? "selected" : ""}>${each.title}</option>`).join("")}</select></label>
    <dl class="tracks">${LANGS.map((lang) => `<dt>${LANGUAGES[lang]}</dt><dd>${mark(status(title, { ...title, profile: profile.id }, lang, draft))}</dd>`).join("")}</dl>
    <h2>${changed ? "If you save" : "Missing now"}</h2>
    <dl class="tracks">${impact.map(([lang, now, then]) => `<dt>${LANGUAGES[lang]}</dt><dd>${now === then ? number(now) : `${number(now)} becomes <b>${number(then)}</b>`}</dd>`).join("")}</dl>
    <div class="buttons"><button type="button" class="primary" data-act="save-profile" ${changed ? "" : "disabled"}>Save changes</button>${changed ? '<button type="button" data-act="discard">Discard</button>' : ""}</div>
    ${changed ? '<p class="quiet">Saving never deletes a subtitle and does not start a search.</p>' : ""}
  </aside></div>`;
}

const dropdown = (field, index, value, options, label) => `<select id="r-${field}-${index}" data-rule="${field}|${index}" aria-label="${label}">${options.map(([key, text]) => `<option value="${key}" ${key === value ? "selected" : ""}>${text}</option>`).join("")}</select>`;

function ruleEditor(rule, index, count) {
  return `<div class="rule"><div class="rule-head"><h3>${LANGUAGES[rule.lang]}</h3>
    ${dropdown("need", index, rule.need, NEED, `${LANGUAGES[rule.lang]}: how important`)}${dropdown("when", index, rule.when, WHEN, `${LANGUAGES[rule.lang]}: when`)}
    <span class="order"><button type="button" data-move="${index}|-1" ${index ? "" : "disabled"} aria-label="Move ${LANGUAGES[rule.lang]} up">Up</button><button type="button" data-move="${index}|1" ${index < count - 1 ? "" : "disabled"} aria-label="Move ${LANGUAGES[rule.lang]} down">Down</button><button type="button" data-remove="${index}">Remove</button></span></div>
    ${rule.choices ? `<ol class="choices">${rule.choices.map((code, place) => `<li><span>${VARIANTS[code]}</span><span class="order">${place ? `<button type="button" data-prefer="${index}|${code}">Prefer</button>` : '<span class="quiet">Preferred</span>'}${rule.choices.length > 1 ? `<button type="button" data-variant="${index}|${code}">Do not accept</button>` : ""}</span></li>`).join("")}</ol>
    ${Object.keys(VARIANTS).filter((code) => !rule.choices.includes(code)).map((code) => `<button type="button" data-variant="${index}|${code}">Accept ${VARIANTS[code]}</button>`).join(" ")}` : ""}</div>`;
}

const missingLanguages = (profile) => LANGS.filter((lang) => !profile.rules.some((rule) => rule.lang === lang)).map((lang) => `<button type="button" data-add="${lang}">Add ${LANGUAGES[lang]}</button>`).join(" ");

const preferences = () => `<dl class="settings-list">
  <div><dt>Count embedded subtitles</dt><dd><label><input type="checkbox" checked> Text</label> <label><input type="checkbox" checked> Picture (PGS, VobSub)</label></dd></div>
  <div><dt>Hearing impaired versions</dt><dd><select aria-label="Hearing impaired versions"><option>Accept, prefer without</option><option>Prefer</option><option>Do not accept</option></select></dd></div>
  <div><dt>File format</dt><dd><select aria-label="File format"><option>SRT or ASS</option><option>SRT only</option></select></dd></div>
  <div><dt>Replace when a better match appears</dt><dd><select aria-label="Replace when a better match appears"><option>Never</option><option>Ask me</option><option>Yes, keep the old file</option></select></dd></div>
  <div><dt>Confidence</dt><dd><select aria-label="Confidence"><option>Same as in Settings</option><option>Strict</option><option>Balanced</option><option>Relaxed</option></select></dd></div></dl>`;

const assignment = (profile, titles) => `<p>${profile.id === "family" ? "Used for everything that no other profile claims." : `Used when a title matches this rule.`}</p>
  ${profile.id === "family" ? "" : `<dl class="settings-list"><div><dt>Folder</dt><dd class="path">${profile.id === "kids" ? "/media/series/Kids, /media/movies/Kids" : "/media/movies/Documentaries"}</dd></div></dl>`}
  <p class="quiet">${plural(titles.reduce((sum, title) => sum + items(title).length, 0), "video")} use this profile. A profile set on a single title always wins.</p>`;

function activity(tab = "now") {
  const body = {
    now: () => `<section><table><thead><tr><th scope="col">Folder</th><th scope="col">State</th><th scope="col">Last full scan</th><th scope="col" class="wide">Found</th></tr></thead><tbody>
      ${SCANS.map((scan) => `<tr><th scope="row" class="path">${scan.folder}</th><td class="${scan.state === "Unavailable" ? "need" : ""}">${scan.state}</td><td>${scan.last}${scan.took ? `<span class="quiet"> in ${scan.took}</span>` : ""}</td><td class="wide">${scan.changes}</td></tr>`).join("")}</tbody></table>
      ${scanProgress()}<div class="buttons"><button type="button" data-act="soon">Pause</button><button type="button" data-act="soon">Stop</button></div><p class="quiet">A stopped scan continues where it left off. Files are only marked as gone after a complete scan.</p></section>`,
    history: () => `<section><table><thead><tr><th scope="col">Time</th><th scope="col">Title</th><th scope="col">What happened</th><th scope="col" class="wide">Why</th><th></th></tr></thead><tbody>
      ${HISTORY.map(([time, title, what, why]) => `<tr><td>${time}</td><th scope="row">${title}</th><td>${what}</td><td class="wide quiet">${why}</td><td class="num">${/added|replaced|renamed/.test(what) ? `<button type="button" data-act="undo" aria-label="Undo for ${title}">Undo</button>` : ""}</td></tr>`).join("")}</tbody></table></section>`,
    providers: () => `<section><table><thead><tr><th scope="col">Provider</th><th scope="col">State</th><th scope="col" class="num wide">Downloaded</th><th scope="col" class="num">Kept</th><th scope="col" class="num">Kept rate</th><th scope="col" class="num wide">Needed sync</th></tr></thead><tbody>
      ${PROVIDERS.map((each) => `<tr><th scope="row">${each.name}</th><td>${each.state}<span class="quiet block">${each.allowance}</span></td><td class="num wide">${each.offered}</td><td class="num">${each.kept}</td><td class="num"><b>${Math.round((each.kept / each.offered) * 100)}%</b></td><td class="num wide">${each.synced}</td></tr>`).join("")}</tbody></table>
      <p class="quiet">Last 30 days. Kept means the subtitle matched the audio and you did not replace or remove it.</p></section>`,
  };
  return `<div class="head"><h1>Activity</h1></div>${tabs([["#activity/now", "Scans", "now"], ["#activity/history", "History", "history"], ["#activity/providers", "Providers", "providers"]], tab, "Activity")}${body[tab]()}`;
}

const CONFIDENCE = [
  { id: "language", name: "Recognizing a language", values: { strict: 0.9, balanced: 0.8, relaxed: 0.65 }, factor: { strict: 2.1, balanced: 1, relaxed: 0.55 }, effect: (count) => `${plural(count, "subtitle")} stay unknown`, base: () => LANGS.reduce((sum, lang) => sum + tally(allTitles, lang).u, 0) },
  { id: "sync", name: "Matching the audio", values: { strict: 0.7, balanced: 0.61, relaxed: 0.5 }, factor: { strict: 1.7, balanced: 1, relaxed: 0.6 }, effect: (count) => `${plural(count, "download")} of the last 911 would wait for you`, base: () => 46 },
  { id: "match", name: "Choosing a search result", values: { strict: 92, balanced: 85, relaxed: 75 }, factor: { strict: 1.9, balanced: 1, relaxed: 0.5 }, effect: (count) => `${plural(count, "search", "searches")} of the last 1,204 would wait for you`, base: () => 187 },
];
const levels = { language: "balanced", sync: "balanced", match: "balanced" };

function settings(section = "libraries") {
  const sections = [["libraries", "Libraries"], ["providers", "Providers"], ["confidence", "Confidence"], ["connections", "Connections"], ["appearance", "Appearance"]];
  const body = {
    libraries: () => `<h2>Libraries</h2><table><thead><tr><th scope="col">Folder</th><th scope="col">Holds</th><th scope="col" class="num">Videos</th><th scope="col">State</th></tr></thead><tbody>${SCANS.map((scan) => `<tr><th scope="row" class="path">${scan.folder}</th><td>${scan.kind}</td><td class="num">${number(scan.files)}</td><td class="${scan.state === "Unavailable" ? "need" : ""}">${scan.state}</td></tr>`).join("")}</tbody></table>
      <button type="button" data-act="soon">Add folder</button>
      <dl class="settings-list"><div><dt>Changes to your files</dt><dd><b>Off.</b> SubMon only reads. <a href="#settings/libraries" data-act="soon">Check a folder before turning this on</a></dd></div>
      <div><dt>Look for changes</dt><dd><select aria-label="Look for changes"><option>Every night at 04:00</option><option>Every 6 hours</option><option>Only when I ask</option></select></dd></div>
      <div><dt>Videos read at once</dt><dd><input type="number" value="4" min="1" max="16" aria-label="Videos read at once"></dd></div></dl>`,
    providers: () => `<h2>Providers</h2><ul class="lines provider-list">${PROVIDERS.map((each) => `<li><div><b>${each.name}</b><span>${each.languages}</span></div><div><span class="${each.waiting ? "need" : ""}">${each.state}</span><span>${each.allowance}</span></div><label><input type="checkbox" checked aria-label="Use ${each.name}"> On</label></li>`).join("")}</ul>
      <form class="account" data-act="account"><h3>OpenSubtitles.com account</h3><label class="field"><span>Username</span><input value="sample-user" autocomplete="off"></label><label class="field"><span>Password</span><input type="password" value="placeholder" autocomplete="off"></label><button type="button" data-act="test">Test sign-in</button></form>`,
    confidence: () => `<h2>Confidence</h2>${CONFIDENCE.map((each) => {
      const level = levels[each.id];
      return `<fieldset class="confidence"><legend>${each.name}</legend><div class="choice">${["strict", "balanced", "relaxed"].map((key) => `<label><input type="radio" name="${each.id}" value="${key}" ${key === level ? "checked" : ""}><span>${key[0].toUpperCase() + key.slice(1)}</span></label>`).join("")}</div>
        <p>${each.effect(Math.round(each.base() * each.factor[level]))}</p>
        <details><summary>Exact value</summary><input type="number" step="${each.id === "match" ? 1 : 0.01}" value="${each.values[level]}" aria-label="${each.name}, exact value"> <span class="quiet">Default ${each.values.balanced}</span></details></fieldset>`;
    }).join("")}<p class="quiet">No setting here lets SubMon overwrite a file or skip the preview of a bulk change.</p>`,
    appearance: () => `<h2>Appearance</h2><fieldset class="confidence"><legend>Theme</legend><div class="choice">${[["device", "Same as this device"], ["light", "Light"], ["dark", "Dark"]].map(([key, text]) => `<label><input type="radio" name="theme" value="${key}" ${key === document.documentElement.dataset.theme ? "checked" : ""}><span>${text}</span></label>`).join("")}</div></fieldset>`,
    connections: () => `<h2>Connections</h2><p>SubMon finds your videos by itself. These are optional.</p><dl class="settings-list">${[["Plex or Jellyfin", "Shows a new subtitle right away"], ["Sonarr", "Checks a new episode within a minute"], ["Radarr", "Checks a new movie within a minute"]].map(([name, use]) => `<div><dt>${name}<span class="quiet block">${use}</span></dt><dd><button type="button" data-act="soon">Connect</button></dd></div>`).join("")}</dl>`,
  };
  return `<div class="head"><h1>Settings</h1></div><div class="settings-page"><nav class="side" aria-label="Settings">${sections.map(([key, text]) => `<a href="#settings/${key}" ${key === section ? 'aria-current="page"' : ""}><b>${text}</b></a>`).join("")}</nav><section>${body[section]()}</section></div>`;
}

const PAGES = {
  overview: (_, query) => overview(query),
  library: (_, query) => library(query),
  title: ([id], query) => titlePage(id, query),
  coverage: (_, query) => coverage(query),
  find: ([id, lang], query) => findPage(id, lang, query),
  profiles: ([id], query) => profiles(id, query),
  activity: ([tab]) => activity(tab),
  settings: ([section]) => settings(section),
};
const STAGE = { find: "Stage 2: find and download", coverage: "Stage 1: read-only library", settings: "Stages 1 and 2", activity: "Stages 1 and 2" };

function render() {
  const [name, ...rest] = route.path;
  const focused = document.activeElement?.id;
  closePopover();
  main.innerHTML = (PAGES[name] ?? PAGES.overview)(rest, route.query);
  if (focused?.match(/^[qr]-/)) document.getElementById(focused)?.focus();
  const active = { title: "library", find: "library" }[name] ?? name;
  $("#nav").innerHTML = ["Overview", "Library", "Coverage", "Profiles", "Activity"].map((text) => `<a href="#${text.toLowerCase()}" ${text.toLowerCase() === active ? 'aria-current="page"' : ""}>${text}</a>`).join("");
  $(".settings").toggleAttribute("aria-current", name === "settings");
  $("#stage").textContent = `Mockup with made-up data. ${STAGE[name] ?? "Stage 1: read-only library"}`;
}

function follow() {
  const [path, query] = decodeURI(location.hash.slice(1) || "overview").split("?");
  const before = route.path.join("/");
  route = { path: path.split("/"), query: Object.fromEntries(new URLSearchParams(query)) };
  if (route.path[0] !== "profiles") draft = null;
  render();
  if (before !== path) {
    scrollTo(0, 0);
    document.title = `${$("h1")?.textContent ?? "SubMon"}, SubMon mockup`;
  }
}

let toastTimer;
function toast(text, undo) {
  $("#toast").innerHTML = `<span>${text}</span>${undo ? '<button type="button">Undo</button>' : ""}`;
  $("#toast").classList.add("open");
  $("#toast button")?.addEventListener("click", () => { undo(); toast("Undone"); render(); });
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => $("#toast").classList.remove("open"), 7000);
}

function closePopover() {
  $(".popover")?.remove();
}

function openPopover(button) {
  closePopover();
  const [id, episodeId, lang] = button.dataset.cell.split("|");
  const title = titleById.get(id);
  const episode = title.episodes.find((each) => each.id === episodeId);
  const state = status(episode, title, lang);
  const box = document.createElement("div");
  box.className = "popover";
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-label", "Episode");
  box.innerHTML = `<b>${title.title}</b><p class="quiet">Season ${episode.season} episode ${episode.number}</p>
    <dl class="tracks">${LANGS.map((each) => `<dt>${LANGUAGES[each]}</dt><dd>${mark(status(episode, title, each))}</dd>`).join("")}</dl>
    ${state === "m" ? `<a class="button primary" href="${link(`find/${id}/${lang}`, { episode: episodeId })}">Find ${LANGUAGES[lang]}</a>` : `<a class="button" href="#title/${id}">Open series</a>`}`;
  document.body.append(box);
  const at = button.getBoundingClientRect();
  box.style.left = `${Math.min(Math.max(8, at.left - 20), innerWidth - box.offsetWidth - 8)}px`;
  box.style.top = `${scrollY + (at.bottom + box.offsetHeight + 60 > innerHeight ? at.top - box.offsetHeight - 8 : at.bottom + 8)}px`;
  $("a", box).focus();
  box.returnTo = button;
}

const ACTIONS = {
  scan: () => toast("Scan started for 2 folders. /media/archive is unavailable and was skipped."),
  soon: () => toast("Not part of this mockup"),
  undo: () => toast("Undone"),
  test: () => toast("Signed in. 17 of 20 downloads left today."),
  check: () => { location.hash = withQuery({ checked: 1, pick: route.query.pick ?? $("[data-pick][aria-selected]").dataset.pick }); },
  save: (button) => {
    const title = titleById.get(route.path[1]);
    const { lang, code, episode } = button.dataset;
    const { have } = episode ? title.episodes.find((each) => each.id === episode) : title;
    const before = { ...have };
    have[lang] = "x";
    if (lang === "es") have.variant = code;
    location.hash = `#title/${title.id}`;
    toast(`${LANGUAGES[lang]} saved for ${title.title}`, () => Object.assign(have, before));
  },
  "save-profile": () => {
    draft.forEach((profile, index) => Object.assign(PROFILES[index], structuredClone(profile)));
    draft = null;
    render();
    toast("Profile saved. No search was started.");
  },
  discard: () => { draft = null; render(); },
};

function editRules(data) {
  const { rules } = draft.find((profile) => profile.id === (route.path[1] ?? "family"));
  if (data.move) {
    const [from, by] = data.move.split("|").map(Number);
    rules.splice(from + by, 0, rules.splice(from, 1)[0]);
  } else if (data.remove) rules.splice(Number(data.remove), 1);
  else if (data.add) rules.push({ lang: data.add, need: "required", when: "always", ...(data.add === "es" ? { choices: ["es-419", "es-ES"] } : {}) });
  else if (data.prefer) {
    const [index, code] = data.prefer.split("|");
    rules[index].choices = [code, ...rules[index].choices.filter((each) => each !== code)];
  } else if (data.variant) {
    const [index, code] = data.variant.split("|");
    const { choices } = rules[index];
    rules[index].choices = choices.includes(code) ? choices.filter((each) => each !== code) : [...choices, code];
  } else return false;
  render();
  return true;
}

document.addEventListener("click", (event) => {
  const button = event.target.closest("button, a, [data-select], [data-pick]");
  if (!event.target.closest(".popover") && !button?.dataset.cell) closePopover();
  if (!button) return;
  const { act, cell: chosen, select: row, pick } = button.dataset;
  if (chosen) openPopover(button);
  else if (act) { event.preventDefault(); ACTIONS[act]?.(button); }
  else if (row) innerWidth < 900 ? (location.hash = `#title/${row}`) : (location.hash = withQuery({ selected: row }));
  else if (pick) location.hash = withQuery({ pick, checked: "" });
  else if (button.tagName === "BUTTON" && draft) editRules(button.dataset);
});
document.addEventListener("change", ({ target }) => {
  if (target.dataset.query) location.hash = withQuery({ [target.dataset.query]: target.value, page: "" });
  else if (target.dataset.rule) {
    const [field, index] = target.dataset.rule.split("|");
    draft.find((profile) => profile.id === (route.path[1] ?? "family")).rules[index][field] = target.value;
    render();
  } else if (target.name === "theme") {
    setTheme(target.value);
  } else if (target.name in levels) {
    levels[target.name] = target.value;
    render();
    $(`input[name="${target.name}"]:checked`).focus();
  }
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && $(".popover")) {
    const { returnTo } = $(".popover");
    closePopover();
    returnTo.focus();
  }
});
$("#find").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = $("#query").value.trim().toLowerCase();
  const found = text && (allTitles.find((title) => title.title.toLowerCase() === text) ?? allTitles.find((title) => title.title.toLowerCase().includes(text)));
  if (found) { location.hash = `#title/${found.id}`; $("#query").value = ""; } else toast(`No title matches "${text.replace(/[<>&]/g, "")}"`);
});
$("#titles").innerHTML = [...LIBRARY.movies.slice(0, KNOWN_MOVIES.length), ...LIBRARY.series.slice(0, KNOWN_SERIES.length)].map((title) => `<option value="${title.title}">`).join("");
const deviceIsDark = matchMedia("(prefers-color-scheme: dark)");
const isDark = () => ({ light: false, dark: true })[document.documentElement.dataset.theme] ?? deviceIsDark.matches;
function setTheme(theme) {
  document.documentElement.dataset.theme = localStorage.theme = theme;
  $("#theme").ariaLabel = $("#theme").title = isDark() ? "Switch to light" : "Switch to dark";
}
setTheme(document.documentElement.dataset.theme);
$("#theme").addEventListener("click", () => {
  setTheme(isDark() ? "light" : "dark");
  if (route.path.join("/") === "settings/appearance") render();
});
addEventListener("hashchange", follow);
follow();
