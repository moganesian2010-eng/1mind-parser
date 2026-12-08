"use strict";

const byId = (id) => document.getElementById(id);
const form = byId("search-form");
const searchButton = byId("search-button");
const demoButton = byId("demo-button");
const state = byId("state");
const stateActions = byId("state-actions");
const table = byId("table-wrap");
const result = byId("result");
const fields = form.elements;
const labels = { telegram: "Telegram", whatsapp: "WhatsApp", mobile: "Сотовый" };
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

function reveal(element) {
  if (reducedMotion.matches) return;
  for (const animation of element.getAnimations()) {
    if (animation.id === "reveal") animation.cancel();
  }
  const animation = element.animate(
    [{ opacity: 0, transform: "translateY(5px)" }, { opacity: 1, transform: "translateY(0)" }],
    { duration: 220, easing: "cubic-bezier(.2,.7,.25,1)" },
  );
  animation.id = "reveal";
}

function showState(type, title, text) {
  state.hidden = false;
  state.className = "state " + type;
  byId("state-title").textContent = title;
  byId("state-text").textContent = text;
  byId("notice").hidden = true;
  byId("local-link").hidden = true;
  stateActions.replaceChildren();
  stateActions.hidden = true;
  table.hidden = true;
  showExport(null);
  reveal(state);
}

function showLocalLaunch() {
  showState("empty", "Поиск работает по локальному адресу", "Запусти «Запуск.cmd» из папки парсера, затем перейди к поиску.");
  byId("local-link").hidden = false;
}

function refreshFilters() {
  const multipleContacts = form.querySelectorAll("input[name=contacts]:checked").length > 1;
  fields.match.disabled = !multipleContacts;
  byId("match-field").hidden = !multipleContacts;
  byId("source-hint").textContent = fields.source.value === "osm"
    ? "OpenStreetMap. Сервер выбирается по городу. Контакты указаны только у части заведений."
    : "Нужен ключ API. Яндекс отдаёт телефоны и основной URL. Отдельных полей для мессенджеров нет.";
}

function readForm(source) {
  return {
    niche: fields.niche.value.trim(),
    city: fields.city.value.trim(),
    limit: Number(fields.limit.value),
    contacts: Array.from(form.querySelectorAll("input[name=contacts]:checked"), (item) => item.value),
    match: fields.match.disabled ? "any" : fields.match.value,
    noWebsite: fields.noWebsite.checked,
    mapsUrl: fields.mapsUrl.value.trim(),
    source,
  };
}

function formatPhone(number) {
  return number.replace(/^(\+7)(\d{3})(\d{3})(\d{2})(\d{2})$/, "$1 $2 $3-$4-$5");
}

function makeLink(url, label, className = "") {
  const a = document.createElement("a");
  a.href = url;
  a.textContent = label;
  a.className = className;
  if (!url.startsWith("tel:")) {
    a.target = "_blank";
    a.rel = "noopener noreferrer";
  }
  return a;
}

function appendRow(body, row, isDemo, source) {
  const line = body.insertRow();
  const identity = line.insertCell();
  const name = document.createElement("p");
  name.className = "org-name";
  name.textContent = row.name;
  const address = document.createElement("p");
  address.className = "org-address";
  address.textContent = row.address || "Адрес не указан";
  identity.append(name, address);

  const cell = line.insertCell();
  const contacts = document.createElement("div");
  contacts.className = "row-contacts";
  for (const [kind, label] of Object.entries(labels)) {
    for (const value of row.contacts[kind]) {
      const title = kind === "mobile" ? formatPhone(value) : label;
      if (isDemo) {
        const pill = document.createElement("span");
        pill.className = "contact";
        pill.textContent = title;
        contacts.append(pill);
      } else {
        const link = makeLink(kind === "mobile" ? "tel:" + value : value, title, "contact");
        link.title = value;
        contacts.append(link);
      }
    }
  }
  cell.append(contacts.childElementCount ? contacts : "—");

  const maps = line.insertCell();
  if (isDemo) {
    const example = document.createElement("span");
    example.className = "org-address";
    example.textContent = "Пример";
    maps.append(example);
  } else {
    const title = source === "osm" ? "Найти на карте ↗" : "Карточка ↗";
    maps.append(makeLink(row.maps, title, "row-map"));
  }
}

function setSource(source) {
  const element = byId("result-source");
  if (source === "osm") {
    element.replaceChildren("Данные ", makeLink("https://www.openstreetmap.org/copyright", "© OpenStreetMap · ODbL"));
  } else if (source === "yandex") {
    element.replaceChildren("Данные ", makeLink("https://yandex.ru/maps/", "Яндекс Карт"));
  } else {
    element.textContent = "Вымышленные данные";
  }
}

function describeCount(count) {
  const ending = count % 10;
  const noun = count >= 11 && count <= 14 ? "заведений" :
    ending === 1 ? "заведение" : ending >= 2 && ending <= 4 ? "заведения" : "заведений";
  return count + " " + noun;
}

function addSearchAction(label, query) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = "secondary";
  button.textContent = label;
  button.addEventListener("click", () => {
    fields.niche.value = query.niche;
    fields.city.value = query.city;
    fields.limit.value = query.limit;
    fields.match.value = query.match;
    fields.noWebsite.checked = query.noWebsite;
    fields.source.value = query.source;
    fields.mapsUrl.value = query.mapsUrl;
    for (const checkbox of form.querySelectorAll("input[name=contacts]")) {
      checkbox.checked = query.contacts.includes(checkbox.value);
    }
    refreshFilters();
    runSearch(query);
  });
  stateActions.append(button);
  stateActions.hidden = false;
}

function showEmptyResults(query, excludedByWebsite) {
  const requested = query.contacts.map((kind) => labels[kind]).join(", ");
  const text = excludedByWebsite > 0
    ? "Контакты подошли, но в этих карточках указан сайт. Исключено: " + describeCount(excludedByWebsite) + "."
    : requested
      ? "В проверенных карточках нет совпадений по выбранным контактам: " + requested + "."
      : "В выбранной нише и области не нашлось заведений, которые прошли фильтры.";
  showState("empty", "Совпадений нет", text);
  if (query.source === "demo") return;
  if (excludedByWebsite > 0) {
    addSearchAction("Искать и с сайтом", { ...query, noWebsite: false });
  }
  if (query.contacts.length && !query.contacts.includes("mobile")) {
    addSearchAction("Искать также с сотовым", { ...query, contacts: [...query.contacts, "mobile"], match: "any" });
  } else if (query.contacts.length > 1 && query.match === "all") {
    addSearchAction("Подойдёт любой из контактов", { ...query, match: "any" });
  } else if (query.contacts.length) {
    addSearchAction("Искать без фильтра по контактам", { ...query, contacts: [], match: "any" });
  }
  const maps = new URL("https://yandex.ru/maps/");
  maps.searchParams.set("text", query.niche + " " + query.city);
  stateActions.append(makeLink(maps.href, "Посмотреть в Яндекс Картах ↗", "secondary"));
  stateActions.hidden = false;
}

function showExport(exportId) {
  byId("export-tools").hidden = !exportId;
  const download = byId("google-export");
  if (exportId) {
    download.href = "api/export/" + encodeURIComponent(exportId);
  } else {
    download.removeAttribute("href");
    byId("export-help").open = false;
  }
}

function render(data, query) {
  const body = byId("results");
  const count = data.rows.length;
  const isDemo = data.source === "demo";
  const place = data.areaMode === "near-city" ? "окрестности города " + data.city :
    data.areaMode === "map" ? "область на карте" : data.city || query.city;
  byId("result-subtitle").textContent = isDemo
    ? "Пример выдачи · вымышленные контакты"
    : query.niche + " · " + place;
  byId("result-meta").textContent = "Найдено: " + describeCount(count) + " из " + data.limit + " запрошенных";
  setSource(data.source);
  body.replaceChildren();
  if (count === 0) {
    showEmptyResults(query, data.excludedByWebsite);
    return;
  }
  for (const row of data.rows) appendRow(body, row, isDemo, data.source);
  state.hidden = true;
  table.hidden = false;
  showExport(data.exportId || null);
  reveal(table);
  const notice = byId("notice");
  notice.hidden = !data.caution;
  notice.textContent = data.caution ? "Показаны частичные результаты. " + data.caution : "";
}

const demoQuery = {
  source: "demo", niche: "Детейлинг", city: "Москва", limit: 3,
  contacts: [], match: "any", noWebsite: false, mapsUrl: "",
};

async function runSearch(query) {
  if (searchButton.disabled) return;
  if (location.protocol === "file:") {
    showLocalLaunch();
    return;
  }
  searchButton.disabled = true;
  demoButton.disabled = true;
  result.setAttribute("aria-busy", "true");
  byId("button-text").textContent = "Ищем…";
  byId("result-subtitle").textContent = query.niche + " · " + query.city;
  byId("result-meta").textContent = "Поиск выполняется";
  setSource(query.source);
  showState("loading", "Ищем заведения", "Проверяем доступные контакты и собираем ссылки.");
  let status;
  try {
    const response = await fetch("api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(query),
      signal: AbortSignal.timeout(85_000),
    });
    status = response.status;
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Запрос не выполнен.");
    render(data, query);
  } catch (error) {
    byId("result-meta").textContent = "Поиск не завершён";
    const text = error.name === "TimeoutError"
      ? "Источник не ответил вовремя. Попробуй сузить область поиска."
      : error instanceof TypeError ? "Проверь соединение и обнови страницу." : error.message;
    showState("error", "Не удалось выполнить поиск", text);
    if (status >= 500 || error.name === "TimeoutError" || error instanceof TypeError) {
      addSearchAction("Повторить поиск", query);
    }
  } finally {
    searchButton.disabled = false;
    demoButton.disabled = false;
    result.removeAttribute("aria-busy");
    byId("button-text").textContent = "Найти заведения";
  }
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  runSearch(readForm(fields.source.value));
});
form.addEventListener("change", refreshFilters);
form.addEventListener("reset", () => requestAnimationFrame(refreshFilters));
demoButton.addEventListener("click", () => runSearch(demoQuery));
for (const button of form.querySelectorAll("[data-niche]")) {
  button.addEventListener("click", () => {
    fields.niche.value = button.dataset.niche;
    fields.niche.focus();
  });
}
refreshFilters();
if (location.protocol === "file:") {
  showLocalLaunch();
}
