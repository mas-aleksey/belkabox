const $ = (id) => document.getElementById(id);

// Порог узкого экрана. То же число стоит в @media выше: вёрстка там раскладывает панели
// столбиком и перебивает сетку, а скрипт по этому же признаку отключает перетаскивание.
const NARROW = matchMedia('(max-width: 700px)');

// Экранная клавиатура: `Shift` на ней нажать нечем, поэтому Enter там переносит строку,
// а отправляет кнопка. Признак — указатель, а не ширина: телефон в альбомной шире 700px,
// а ноутбук с тачскрином остаётся `fine` (тач у него виден только в `any-pointer`).
const TOUCH = matchMedia('(pointer: coarse)');

// Вкладка стучится на сервер вечно, и хуже всего это выглядит при истёкшей сессии SSO:
// каждый запрос уходит редиректом на вход и выписывает там куку состояния. Довести вход
// из XHR всё равно нельзя: OIDC требует перехода верхнего уровня, то есть перезагрузки
// страницы. Поэтому после серии отказов вкладка встаёт и зовёт человека.
//
// Счётчик в `get`, а не в `tick`: через него ходят и статус, и список сессий, и поиск,
// и любой из них одинаково молотит впустую. Успех любого запроса сбрасывает серию —
// одиночный таймаут при живом сервере вкладку не роняет. Потоки SSE сюда не попадают,
// но `dead` гасит и их: браузер переподключает поток сам и остановить его больше нечем.
// --- dead:begin ---
const DEAD = 5;  // подряд неудачных запросов, примерно пятнадцать секунд
let fails = 0;
let dead = false;

// Ответ сервера или отказ. Редирект на вход `fetch` проходит молча и отдаёт 200 со
// страницей входа: по `r.ok` это успех, json там нет, и вкладка оставалась белой —
// данные не пришли, а сказать об этом было некому. Тип ответа тут единственный честный
// признак. Серии ждать незачем: html вместо json — это точно вход, а не помеха связи.
// Заголовок вкладки приходит из шаблона со стороны сервера — это имя инстанса. Держим
// его здесь, чтобы плашка обрыва могла вернуть имя на место.
// Порог «контекст на исходе»: заливка краснеет, и в окне, и в строке списка. 80% —
// чтобы успеть закончить мысль или сжать сессию, а не узнать об этом на пределе.
const CTX_FULL = 0.8;
const TITLE = document.title;

const payload = (r) => {
  if (!r.ok) throw r.status;
  if (!(r.headers.get('content-type') || '').includes('json')) {
    if (!dead) offline();
    throw 'вход';
  }
  return r.json();
};

const get = (u) => fetch(u).then(payload)
  .then((v) => { fails = 0; return v; },
        (e) => { if (++fails >= DEAD && !dead) offline(); throw e; });

// Кнопка, а не автоматическая перезагрузка: панель могла быть не пуста, а перезагрузка
// посреди набранного промпта — потеря работы.
function offline() {
  dead = true;
  // Имя инстанса в заголовке ставит сервер, поэтому берём то, что есть, а не пишем
  // «claude» заново: иначе после обрыва связи вкладка теряла бы, чья она.
  document.title = '⚠ ' + TITLE;
  $('dead').hidden = false;
}
// --- dead:end ---
const postJSON = (u, body) => fetch(u, { method: 'POST',
  headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
const post = (u, body) => postJSON(u, body).then(payload);

// POST, который сам объясняет отказ. Ручки дерева и списка пишут причину словами —
// «папка не пуста», «такое имя уже занято», «над сессией идёт прогон», — и показать
// вместо неё код значит потерять единственное, что объясняет отказ. Отсюда своя обёртка
// вместо `post`: тот отдаёт только статус и молчит о тексте.
//
// Неудача возвращает null и уже сказала человеку; вызывающему остаётся один `if`. До
// 2026-09-25 это были четыре копии, и все четыре разошлись в мелочах.
async function ask(url, body, what) {
  const r = await postJSON(url, body);
  const text = await r.text();
  if (!r.ok) { alert(text || (what + ': ' + r.status)); return null; }
  try { return JSON.parse(text); } catch (e) { return {}; }
}

// Буфер обмена одной строкой. Три места копируют в него (путь в шапке окна, путь в
// дереве, блок кода в логе), и у каждого был свой способ промолчать при отказе.
const copy = async (text) => {
  try { await navigator.clipboard.writeText(text); return true; }
  catch (e) { return false; }
};

const esc = (s) => String(s).replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const uid = () => (crypto.randomUUID ? crypto.randomUUID() : String(Math.random()).slice(2));

// Усилие новых окон. Названо явно, а не оставлено на CLI: его дефолт не указан ни в
// `--help`, ни в событии init, и молча меняться может с версией.
// `medium` с 2026-09-30, до того стоял `high`: большинство промптов в панели — короткие
// вопросы и правки, и платить за них верхним усилием незачем. Кому нужно выше, поднимает
// селектором в своём окне, и выбор переживает F5.
const EFFORT = 'medium';

// --- hue:begin ---
// Оттенок окна — середина самого широкого свободного промежутка на круге. Насыщенность
// и светлота заданы в CSS одинаковыми для всех, поэтому панели отличаются только тоном
// и выглядят одной семьёй.
//
// Список из шести тонов стоял тут до 2026-09-26 и держал две пары в 55° друг от друга —
// синий с пурпурным и бирюзовый с синим. Седьмое окно и вовсе повторяло чужой тон:
// список кончался, и брался остаток по числу панелей. Шаг золотого угла, стоявший
// следом, разносил хуже: он не смотрит, где именно пусто.
//
// Занятыми считаются цвета открытых окон и цвета закрытых сессий: карта `hues` живёт
// дольше окна, и вернувшаяся сессия обязана мигать тем же оттенком.
// MIN_GAP — с какого расстояния два окна считаются одноцветными. Не 40: восемь окон на
// круге столько не держат (там выходит 22), и порог повыше гонял бы перекраску по кругу.
const HUE0 = 250, MIN_GAP = 20;
const arc = (a, b) => { const d = Math.abs(a - b) % 360; return Math.min(d, 360 - d); };
const freeHue = () => {
  const used = [...panes.map(x => x.hue), ...Object.values(hues)]
    .filter(h => typeof h === 'number').sort((a, b) => a - b);
  if (!used.length) return HUE0;
  let best = (used[0] + 180) % 360, wide = -1;
  used.forEach((a, i) => {
    const gap = (((used[(i + 1) % used.length] - a) % 360) + 360) % 360 || 360;
    if (gap > wide) { wide = gap; best = Math.round(a + gap / 2) % 360; }
  });
  return best;
};
// Разъехавшиеся оттенки чиним один раз, на загрузке страницы. Раскладка живёт в
// localStorage, и цвета в ней бывают из прежней палитры, из копии между вкладками или
// просто повторяются, если их выдавал старый код. Позже перекрашивать нельзя: окно, у
// которого цвет сменился на глазах, человек теряет из виду.
//
// Первому из совпавших цвет оставляем, двигаем следующих: так меняется меньше окон, и
// то, на которое человек смотрел, остаётся прежним.
//
// Работает по `panes` и только по ним: `freeHue` смотрит туда же, и на чужом списке
// двое переназначенных могли бы получить один цвет — он бы их просто не видел.
function spreadHues() {
  const seen = [];
  for (const p of panes) {
    if (typeof p.hue !== 'number' || seen.some(h => arc(h, p.hue) < MIN_GAP)) {
      p.hue = undefined;
      p.hue = freeHue();
    }
    seen.push(p.hue);
  }
}
// --- hue:end ---

// Панели переживают F5: в них лежит id, который на сервере служит скоупом запуска,
// поэтому после перезагрузки «стоп» бьёт по своему прогону, а не по чужому.
// Аварийный выход: `?reset` в адресе стирает сохранённые окна и открывает панель
// чистой. Раскладка — единственное состояние, которое портит вид раньше, чем до кнопок
// можно дотянуться: 18.09.2026 белый экран пришлось лечить инспектором, другого пути
// не было. Стираем до чтения — ниже `panes` уже разобран, и сброс опоздал бы. Адрес
// чистим сразу: иначе следующий F5 стёр бы раскладку заново.
if (new URLSearchParams(location.search).has('reset')) {
  localStorage.removeItem('panes');
  history.replaceState(null, '', location.pathname);
}
let panes = JSON.parse(localStorage.getItem('panes') || '[]');
// Сетка выросла с 12x8 до 60x24, а клетки панелей лежат в localStorage. Без пересчёта
// после обновления все окна съёжились бы в левый верхний угол в пятую долю прежнего
// размера. Разовый проход, помеченный ключом; промах лечится кнопкой «разложить окна».
if (localStorage.getItem('grid') !== '60x24') {
  const grow = (x) => {
    if (!x) return;
    x.c = (x.c - 1) * 5 + 1; x.w *= 5;
    x.r = (x.r - 1) * 3 + 1; x.h *= 3;
  };
  for (const p of panes) { grow(p); grow(p.prev); }
  localStorage.setItem('panes', JSON.stringify(panes));
  localStorage.setItem('grid', '60x24');
}
const save = () => localStorage.setItem('panes', JSON.stringify(panes));

// Отправленный промпт панель печатает сразу, а через секунды он же приезжает из
// транскрипта. Держим его тут, чтобы снять дубль. Не в самой панели: она уходит в
// localStorage, и после F5 залипшее эхо съело бы строку из истории.
const echoes = new Map();

// Серая подсказка панели: что CLI предсказал следующим промптом. Копия того, что
// приехало со статусом, — её читает Tab. Не в самой панели, потому что `panes` уходит
// в localStorage: залипшая подсказка вставлялась бы по Tab, не показавшись серым, а
// настоящую держит бот и отдаёт на каждом тике.
const hints = new Map();

// --- pin:begin ---
// Полоска сверху лога: чей это ход. Промпт, уехавший за верхний край, остаётся здесь,
// пока читаешь ответ на него, и сменяется предыдущим, когда проматываешь выше.
//
// Сам промпт `position:sticky` не делаем — так было сделано сначала, и длинный промпт,
// закрепившись, занимал всё окно: он же не обрезан, в логе лежит полный текст. Обрезать
// его на месте нельзя, это меняет высоту строки в потоке и дёргает прокрутку под рукой.
// Поэтому закреплена отдельная строка поверх лога, а сам текст в потоке не трогаем.
function showPin(box, pin) {
  const top = box.getBoundingClientRect().top;
  let cur = null;
  // Последний промпт, чей верх уже выше края: ниже него идёт ответ, который и читают.
  // Идём по всем — в длинном логе их десятки, не тысячи, и считаем только по прокрутке.
  for (const b of box.querySelectorAll('.user')) {
    if (b.getBoundingClientRect().top > top + 1) break;
    cur = b;
  }
  // Подписи «ты» в промпте больше нет (2026-10-16), поэтому текст берётся целиком.
  pin.textContent = cur ? cur.textContent.trim() : '';
  pin.hidden = !cur;
}
// --- pin:end ---

// --- echo:begin ---
// Сравниваем по схлопнутым пробелам: слеш-команда возвращается из транскрипта собранной
// заново из `<command-name>` и `<command-args>`, и лишний пробел или перенос между
// командой и текстом делал строки разными. Набранное человеком и пересобранное claude
// совпадают только с точностью до пробелов.
const norm = (s) => String(s).replace(/\s+/g, ' ').trim();

// Дубли своих промптов. Ищем по всей очереди, а не только в голове: промпт, который до
// транскрипта не доехал (отменён из очереди, съеден ошибкой), застревал первым и глушил
// сверку для всех следующих — с этого момента каждый промпт панели печатался дважды.
//
// Запись — `{text, at, nodes}`: время отправки нужно уборке ниже, узлы — вызывающему.
//
// Возвращаем совпавшие записи, а не отфильтрованные элементы. До 2026-09-29 было
// наоборот: из транскрипта выбрасывался промпт, а на экране оставалась локальная копия
// на своём месте — то есть в момент отправки. Три промпта подряд вставали тремя пузырями
// сверху, а ответы ложились в конец, и порядок чинился только перезагрузкой. Теперь место
// в логе задаёт транскрипт, а локальную копию снимает вызывающий.
//
// Функция осталась чистой: DOM трогает `absorb`, и её node-тест не тянет за собой
// подставную страницу.
function dropEcho(items, queue) {
  const hit = [];
  for (const it of items) {
    if (it.role !== 'user' || !queue.length) continue;
    const at = queue.findIndex(e => e.text === norm(it.text));
    if (at >= 0) hit.push(queue.splice(at, 1)[0]);
  }
  return hit;
}

// Уборка застрявших записей. Запись снимается встречей в транскрипте, а промпт, который
// туда не попал, оставался в памяти вкладки навсегда и однажды съедал законный повтор
// того же текста: на экране оставалась локальная копия, а после F5 не оставалось ничего.
//
// Чистим не по одному таймеру: промпт может ждать в очереди сколько угодно, и его строка
// появится только когда до него дойдёт очередь — сорок минут ожидания выглядели бы как
// «протухло». Поэтому два условия вместе: в панели ничего не идёт и очередь пуста, то
// есть всё, что могло попасть в транскрипт, уже попало, — и записи больше ECHO_IDLE.
// Задержка тут страховка от гонки: между отправкой и появлением прогона в `/api/status`
// проходит секунда-другая, и без неё эхо снималось бы раньше, чем начался запуск.
const ECHO_IDLE = 30000;
function sweepEchoes(pane, idle, now) {
  const queue = echoes.get(pane);
  if (!queue || !idle) return;
  const left = queue.filter(e => now - e.at < ECHO_IDLE);
  if (left.length) echoes.set(pane, left);
  else echoes.delete(pane);
}
// --- echo:end ---
// Показанная ошибка — чтобы не перерисовывать её на каждом тике.
const shownErr = new Map();
// Показанный ответ местной команды — по той же причине: он приходит в каждом ответе
// /api/status, пока в панели не начнут следующий запуск.
const shownLocal = new Map();
// Показанный итог прогона — по времени, а не по тексту: два одинаковых прогона подряд
// дают посимвольно равные строки, и сравнение текстов проглотило бы второй.
const shownStats = new Map();

// Строку в лог — один раз на значение: статус приносит его на каждом тике, пока в
// панели не начнут следующий запуск. `key` — по чему узнавать уже показанное; у итога
// прогона это время, а не текст. Пустое значение забывает показанное, и тот же текст
// после нового запуска покажется снова.
function showOnce(shown, p, value, key, draw) {
  if (!value) { shown.delete(p.pane); return; }
  if (shown.get(p.pane) === key) return;
  shown.set(p.pane, key);
  draw();
}

// Список моделей на всю вкладку: один запрос за её жизнь. Каталог на сервере живёт
// шесть часов, и опрашивать его чаще, чем человек жмёт F5, незачем.
// Запасная тройка нужна ровно на случай, когда каталог не прочитался: панель без выбора
// модели хуже, чем панель с устаревшим выбором.
let MODELS = [];
const FALLBACK = [{ id: 'opus', name: 'opus' }, { id: 'sonnet', name: 'sonnet' },
                  { id: 'haiku', name: 'haiku' }];

// Чем ходит бот, когда в панели ничего не выбрано: `{id, name}` из каталога. Панель
// показывает эту модель как обычную строку списка, а не отдельным пунктом «общая» — для
// человека тут одна вещь, какая модель отвечает, а не две.
let botModel = null;

// Сохранённое значение, которого в каталоге нет (снятая модель, незнакомый алиас),
// остаётся отдельной строкой: молча подменить выбор панели значит соврать про то, чем
// она ходит. Пустой пункт живёт ровно до первого ответа сервера — пока модель бота
// неизвестна, показывать в списке нечего.
function fillModels(p, sel) {
  const list = MODELS.length ? MODELS : FALLBACK;
  const value = p.model || botModel?.id || '';
  const known = list.some(m => m.id === value);
  sel.innerHTML = (value ? '' : '<option value="">…</option>') +
    (value && !known ? `<option value="${esc(value)}">${esc(value)}</option>` : '') +
    list.map(m => `<option value="${esc(m.id)}">${esc(m.name)}</option>`).join('');
  sel.value = value;
}

// Перерисовать выпадашки всех панелей: приехал каталог или сменилась модель бота.
function refillModels() {
  for (const p of panes) {
    const sel = document.getElementById('pane-' + p.pane)?.querySelector('.model');
    if (sel) fillModels(p, sel);
  }
}

async function loadModels() {
  try { MODELS = await get('api/models'); } catch (e) { return; }
  refillModels();
}

// --- tree:begin ---
// Сайдбар — дерево проектов, а не список одного из них. Выпадашка стояла тут до
// 2026-09-25 и была единственной дорогой к чужой сессии: переключил — потерял из виду
// всё остальное. Теперь проекты лежат строками, раскрытые показывают свои сессии, а «+»
// в строке заводит сессию именно в этом проекте.
//
// Раскрытые помним между заходами: набор путей в localStorage. Первый заход раскрывает
// последний использованный проект — тот самый ключ `proj`, что помнила выпадашка.
const open = new Set(JSON.parse(localStorage.getItem('open') || '[]'));
const saveOpen = () => localStorage.setItem('open', JSON.stringify([...open]));

// Последний ответ сервера: по нему перерисовываем дерево на раскрытии и сворачивании,
// не дёргая сервер. Данные те же, меняется только что показано.
let TREE = { projects: [], lists: [] };
let SOLO = false;

// Списки сессий тянем только у раскрытых проектов: на каждую строку сервер читает
// транскрипт ради заголовка (12–18 мс на проект, замер 2026-09-25), а дерево
// перечитывается каждые пятнадцать секунд. Свёрнутой строке хватает числа сессий — его
// отдаёт `api/projects` перечислением каталога, без чтения файлов.
async function loadTree() {
  const ps = await get('api/projects');
  // Первый заход раскрывает последний использованный проект — тот самый ключ `proj`,
  // что помнила выпадашка. Решаем это до запроса списков, иначе раскрытый на этом же
  // проходе проект остался бы без содержимого до следующего тика.
  if (!open.size) {
    const saved = localStorage.getItem('proj');
    const first = ps.some(x => x.path === saved) ? saved : ps[0]?.path;
    if (first) { open.add(first); saveOpen(); }
  }
  // Один проект (`ROOT_ONLY` у ассистента) — дерево без веток: плоский список сессий
  // корня, всегда раскрытый. Окна, открытые до перехода, смотрят в старые проекты,
  // а их транскрипты переехали в корень: переводим окна туда же, иначе промпт в них
  // получил бы 400 «нет такого проекта».
  SOLO = ps.length === 1;
  if (SOLO) {
    open.add(ps[0].path);
    const moved = panes.filter(p => p.project !== ps[0].path);
    moved.forEach(p => { p.project = ps[0].path; });
    if (moved.length) save();
  }
  const want = ps.filter(x => open.has(x.path));
  const lists = await Promise.all(want.map(
    x => get('api/sessions?project=' + encodeURIComponent(x.path)).catch(() => [])));
  TREE = { projects: ps, lists: Object.fromEntries(want.map((x, i) => [x.path, lists[i]])) };
  drawProjects();
}

// Строка сессии. `data-project` на самой строке, а не в замыкании: те же строки рисует
// поиск, а у него каждая может быть из своего проекта.
const rowHTML = (s, project, withName) =>
  `<button data-id="${s.id}" data-project="${esc(project)}" data-title="${esc(s.title)}"` +
  ` data-ago="${esc(s.ago)}">` +
  // Заливка контекста — слоем под текстом, поэтому и заголовок строки завёрнут в `.tt`:
  // голый текстовый узел поверх слоя не положить, позиционировать его не за что.
  `<i class=ctx></i>` +
  `<span class=meta>` +
    `<span class=rename title="переименовать">\u270e\ufe0e</span>` +
    `<span class=rm title="удалить сессию">\u2715</span>` +
    `<span class=ago>${esc(s.ago)}</span></span>` +
  `<span class=tt>${esc(s.title.length > 42 ? s.title.slice(0, 42) + '\u2026' : s.title)}</span>` +
  (withName ? `<span class=pj>${esc(project.split('/').pop())}</span>` : '') +
  (s.snippet ? `<span class=snip>${esc(s.snippet)}</span>` : '') + '</button>';

function drawProjects() {
  const { projects: ps, lists } = TREE;
  if (SOLO) return drawFlat(ps[0].path, lists[ps[0].path]);
  $('list').innerHTML = ps.map((x) => {
    const on = open.has(x.path);
    // Число у свёрнутого — с сервера, у раскрытого — длина списка: он показывает
    // тридцать свежих, и писать рядом с ними большее число было бы неправдой.
    const rows = lists[x.path];
    return `<div class=node><button class=head data-path="${esc(x.path)}">` +
      `<span class=add title="новая сессия в ${esc(x.name)}">+</span>` +
      `<span class=n>${rows ? rows.length : (x.sessions ?? 0)}</span>` +
      `<span class=caret>${on ? '\u25be' : '\u25b8'}</span> ${esc(x.name)}</button>` +
      (on ? `<div class=kids>` +
            ((rows || []).map(s => rowHTML(s, x.path)).join('') ||
             `<div class=none>${rows ? 'сессий нет' : '\u2026'}</div>`) + '</div>' : '') +
      '</div>';
  }).join('') || '<div class=none>проектов нет</div>';

  for (const h of $('list').querySelectorAll('.head')) {
    const path = h.dataset.path;
    h.onclick = () => {
      const on = !open.has(path);
      on ? open.add(path) : open.delete(path);
      saveOpen();
      // Свернуть — просто перерисовать. Раскрыть — сходить за списком: у свёрнутого его
      // в TREE нет, и до ответа в ветке стоит многоточие.
      drawProjects();
      if (on) loadTree().catch(() => {});
    };
    // «+» внутри строки проекта: всплытие обрываем, иначе заведение сессии заодно
    // сворачивало бы проект, из которого её завели.
    h.querySelector('.add').onclick = (e) => {
      e.stopPropagation();
      localStorage.setItem('proj', path);
      addPane({ pane: uid(), project: path, session: null, next: 0 });
    };
  }
  wireRows();
}
// Плоский список: строка «+ новая сессия» сверху вместо «+» в заголовке проекта.
function drawFlat(path, rows) {
  $('list').innerHTML = `<button class=newsess>+ новая сессия</button>` +
    ((rows || []).map(s => rowHTML(s, path)).join('') ||
     `<div class=none>${rows ? 'сессий нет' : '\u2026'}</div>`);
  $('list').querySelector('.newsess').onclick = () =>
    addPane({ pane: uid(), project: path, session: null, next: 0 });
  wireRows();
}
// --- tree:end ---

function wireRows() {
  for (const b of $('list').querySelectorAll('button[data-id]')) {
    const project = b.dataset.project;
    b.onclick = () => addPane({ pane: uid(), project, session: b.dataset.id, next: 0,
                                title: b.dataset.title });
    // Карандаш живёт внутри кнопки, поэтому всплытие обрываем: иначе переименование
    // заодно открывало бы сессию в новой панели. Диалог ввода браузерный — своей формы
    // ради одной строки текста тут не надо. Обновляем через `runFind`, а не
    // `loadTree`: он сам знает, дерево сейчас на экране или результаты поиска.
    b.querySelector('.rename').onclick = async (e) => {
      e.stopPropagation();
      const name = prompt('имя сессии, пустое снимет', b.dataset.title);
      if (name === null) return;
      await post('api/name', { session: b.dataset.id, name });
      runFind();
    };
    // Удаление необратимо, поэтому спрашиваем именем сессии, а не «вы уверены?»:
    // строки в списке похожи, и промах мышью по соседней стоил бы транскрипта.
    // Панели этой сессии закрываем — читать им больше нечего.
    b.querySelector('.rm').onclick = async (e) => {
      e.stopPropagation();
      if (!confirm('удалить сессию «' + b.dataset.title.slice(0, 60) + '»? это навсегда'))
        return;
      if (!await ask('api/drop', { project, session: b.dataset.id }, 'не удалить')) return;
      panes.filter(x => x.session === b.dataset.id).forEach(closePane);
      runFind();
    };
  }
  markList();
  syncTitles();
}

// --- mark:begin ---
// Строка сессии в списке слева несёт три разных вещи, и они складываются:
//   заливка   — эта сессия открыта в панели, вот она на экране;
//   мигание   — над сессией идёт запуск, чей угодно: панели, закрытой панели, Telegram;
//   точка     — запуск кончился, а окна не было, то есть ответ никто не видел.
// Метки кладём отдельным проходом, а не в разметку строки в `rowHTML`: дерево
// перерисовывается целиком каждый пятый тик, и вписанное в разметку живёт до него.
const busySessions = new Set();
// Цвет переживает панель: закрыли окно, а строка обязана мигать тем же оттенком. Карта
// маленькая по построению — цвет держим ровно пока он нужен, чистка в `trackRuns`.
const hues = JSON.parse(localStorage.getItem('hues') || '{}');
// Непросмотренные ответы переживают F5: метку снимает только открытие сессии.
const done = new Set(JSON.parse(localStorage.getItem('done') || '[]'));
const saveMarks = () => {
  localStorage.setItem('hues', JSON.stringify(hues));
  localStorage.setItem('done', JSON.stringify([...done]));
};

const canNotify = () => 'Notification' in window && Notification.permission === 'granted';

// Ответ пришёл в закрытое окно: на экране нет ни панели, ни таймера, только точка в
// строке списка — а её легко не заметить и на видимой вкладке. Поэтому проверки
// `document.hidden` тут нет, в отличие от `notifyDone` про открытые панели.
// Заголовок берём из строки списка: проект и название ушли вместе с панелью, а строка
// несёт своё название в `data-title`. Строки может не быть — выбран другой проект или
// сессия не попала в тридцать свежих. Тогда сообщаем без названия.
function notifyClosed(session) {
  if (!canNotify()) return;
  const row = document.querySelector('#list button[data-id="' + session + '"]');
  new Notification('claude · ответ готов',
    { body: row?.dataset.title?.slice(0, 80) || 'окно было закрыто', tag: session });
}

// Живые запуски сервер отдаёт целиком, с id сессии у каждого. Панели тут не при чём:
// сопоставление с ними ничего не даёт, а мигать должна любая занятая сессия.
// Сколько идёт прогон каждой занятой сессии. Та же секунда, что в таймере окна, и из
// того же `st.runs` — отдельного источника у списка нет, а окно бывает закрыто.
const runSecs = new Map();

function trackRuns(runs) {
  const live = new Set(runs.map(r => r.session).filter(Boolean));
  runSecs.clear();
  for (const r of runs) if (r.session) runSecs.set(r.session, r.secs);
  for (const id of live) {
    done.delete(id);                       // снова работает — прошлый ответ уже неважен
    if (!(id in hues)) hues[id] = freeHue();
  }
  // Занятость пропала, а окна нет: ответ пришёл в пустоту, о нём и сообщает точка.
  for (const id of busySessions)
    if (!live.has(id) && !panes.some(x => x.session === id)) { done.add(id); notifyClosed(id); }
  busySessions.clear();
  for (const id of live) busySessions.add(id);
  // Цвет забываем, как только он перестал быть нужен. Иначе карта растёт, а `freeHue`
  // видит все шесть оттенков занятыми и начинает выдавать совпадающие.
  for (const id of Object.keys(hues))
    if (!live.has(id) && !done.has(id) && !panes.some(x => x.session === id)) delete hues[id];
  saveMarks();
}

function markList() {
  for (const b of document.querySelectorAll('#list button[data-id]')) {
    const id = b.dataset.id;
    const p = panes.find(x => x.session === id);
    const hue = p ? (p.hue ?? HUE0) : hues[id];
    // Готовность зеркалим с самой панели, своей памяти не заводим: состояние одно, и
    // снимается оно в одном месте — `raise`, то есть кликом по окну. Развёрнутое во весь
    // экран окно закрывает соседей, и штриховка готового оказывается под ним; строка
    // списка — единственное место, где её видно.
    const el = p && document.getElementById('pane-' + p.pane);
    const ready = !!el && el.classList.contains('ready');
    const bad = ready && el.classList.contains('bad');
    b.classList.toggle('open', !!p);
    // Контекст показываем только у открытых: у закрытой сессии его взять неоткуда,
    // кроме как перечитав её транскрипт, а полоска — не повод для такого прохода.
    if (p?.ctx === undefined) { b.style.removeProperty('--ctx'); delete b.dataset.full; }
    else {
      b.style.setProperty('--ctx', (p.ctx * 100).toFixed(1) + '%');
      if (p.ctx >= CTX_FULL) b.dataset.full = '1'; else delete b.dataset.full;
    }
    b.classList.toggle('busy', busySessions.has(id));
    // Пока идёт прогон, на месте возраста тикает его время: место у правого края одно,
    // и два числа подряд в узком сайдбаре не помещаются. Возраст занятой строки и так
    // всегда «0с» — транскрипт пишется прямо сейчас. Исходное значение лежит в
    // `data-ago`, иначе после прогона строка осталась бы с застывшим таймером.
    const ago = b.querySelector('.ago');
    if (ago) ago.textContent = runSecs.has(id) ? fmt(runSecs.get(id)) : b.dataset.ago;
    b.classList.toggle('done', done.has(id));
    b.classList.toggle('ok', ready && !bad);
    b.classList.toggle('bad', bad);
    b.title = bad ? 'прогон упал'
            : ready ? 'прогон закончился'
            : done.has(id) ? 'ответ пришёл, пока окно было закрыто' : '';
    if (hue !== undefined) b.style.setProperty('--hue', hue);
    else b.style.removeProperty('--hue');
  }
}

// Заголовок панели был снимком на момент её открытия, а имя сессии живое: сервер берёт
// его из последнего промпта в транскрипте. Отсюда расхождение — строка слева менялась
// после каждого промпта, в панели висел текст, с которым её открыли.
//
// Догоняем на том же обновлении списка: другого источника свежего имени у панели нет,
// а список и так перечитывается с сервера каждый пятый тик. Отдельным проходом, а не
// внутри `markList`: тот кладёт метки на строки, а это обратное направление — из списка
// в панель.
function syncTitles() {
  let changed = false;
  for (const b of document.querySelectorAll('#list button[data-id]')) {
    const p = panes.find(x => x.session === b.dataset.id);
    if (!p || !b.dataset.title || p.title === b.dataset.title) continue;
    p.title = b.dataset.title;
    setWho(p);
    changed = true;
  }
  if (changed) save();  // один раз на проход: `panes` уезжает в localStorage целиком
}
// --- mark:end ---

// Поиск идёт по всем проектам сразу: вопрос «где я это обсуждал» иначе не отвечается,
// а именно он и гонял в выпадашку. Сервер сканирует транскрипты и отдаёт фрагмент вокруг
// попадания. Дебаунс, потому что скан хоть и быстрый, но не на каждую букву.
let findTimer = null;

function scheduleFind() {
  clearTimeout(findTimer);
  findTimer = setTimeout(runFind, 300);
}

async function runFind() {
  const q = $('find').value.trim();
  if (!q) return loadTree();
  try {
    const found = await get('api/search?q=' + encodeURIComponent(q));
    // Результаты плоским списком, у каждой строки подпись проекта: раскладывать их
    // обратно по веткам значит прятать половину найденного под свёрнутыми узлами.
    $('list').innerHTML = found.map(s => rowHTML(s, s.project, !SOLO)).join('') ||
      '<div class=none>ничего не нашлось</div>';
    wireRows();   // сам зовёт markList и syncTitles
  } catch (e) { /* следующий ввод попробует снова */ }
}

// Сетка фиксированного размера в клетках: 12 на 8. Клетка — доля области, а не пиксели,
// поэтому панели тянутся и сжимаются вместе с окном, сохраняя свои пропорции. Панель по
// умолчанию 6x4, то есть ровно четверть: четыре сессии раскладываются по углам.
// Сетка 60 на 24, а не 12 на 8: 12 не делится на 5 и на 7, и остаток раздавался
// соседям — пять окон в ряд выходили 2,3,2,3,2 клетки, то есть каждое второе в полтора
// раза шире. 60 делится на 1..6 и на 10 и 12, 24 — на 1,2,3,4,6,8,12; разброс остаётся
// только на семи окнах и падает с 2x до 1.13x.
// Зазор между окнами перенесён из `gap` сетки в `margin` самих окон. При 60 колонках
// `gap:8px` съедал бы 59 промежутков, то есть 472 пикселя ширины области; у margin
// промежуток один на пару соседей, сколько бы колонок ни было.
const COLS = 60, ROWS = 24, W = COLS / 2, H = ROWS / 2, PAD = 4;
// Нижний предел размера — прежняя клетка 12x8. Без него окно тянется до 1/60 ширины,
// а это полоска в тридцать пикселей, из которой уже не выбраться мышью.
const MINW = COLS / 12, MINH = ROWS / 8;
const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

// Шаг клетки меряем по факту, а не считаем от константы: окно могли изменить, а grid
// пересчитал доли сам. Поэтому перетаскивание точно и до, и после ресайза окна.
const colStep = () => ($('panes').clientWidth - PAD * 2) / COLS;
const rowStep = () => ($('panes').clientHeight - PAD * 2) / ROWS;

// Прямоугольник обязан лежать внутри сетки: за её краем grid добавил бы неявные ряды,
// и панель уехала бы за границу области.
function fit(p) {
  p.w = clamp(p.w || W, MINW, COLS);
  p.h = clamp(p.h || H, MINH, ROWS);
  p.c = clamp(p.c || 1, 1, COLS - p.w + 1);
  p.r = clamp(p.r || 1, 1, ROWS - p.h + 1);
}

function applyGeom(p) {
  const el = document.getElementById('pane-' + p.pane);
  if (!el) return;
  for (const k of ['c', 'r', 'w', 'h']) el.style.setProperty('--' + k, p[k]);
}

// --- place:begin ---
// Разворот на всю область и возврат. Прежний прямоугольник живёт в самой панели,
// поэтому переживает F5: развёрнутое окно и после перезагрузки знает, куда вернуться.
// Отдельного режима нет — это обычная геометрия, и перетащить развёрнутое окно или
// потянуть его за угол можно так же, как любое другое. Любая такая правка руками стирает
// память о прежнем размере: возвращать после неё некуда.
function zoom(p) {
  if (p.prev) { Object.assign(p, p.prev); p.prev = null; }
  else { p.prev = { c: p.c, r: p.r, w: p.w, h: p.h }; p.c = p.r = 1; p.w = COLS; p.h = ROWS; }
  applyGeom(p);
  drawZoom(p);
}

// Целевая пропорция окна, ширина к высоте: в окне чат, и узкое высокое читается лучше
// приземистого. Это калибровка, а не закон — число меняет всю раскладку разом.
const CELL = 0.8;

// Плитка на всех: столбцов столько, чтобы окно вышло ближе к CELL на этом экране.
// Нужна ровно там, где подбор места бессилен: четыре окна по четверти занимают сетку
// целиком, и пятому некуда встать, как его ни ужимай. Расставляет и уже открытые —
// молча ложиться поверх них хуже, чем подвинуть их один раз на глазах.
//
// Корень из числа окон, стоявший тут раньше, про экран не знал: на широком мониторе он
// клал приземистые окна, а остаток клеток терял вовсе. При семи окнах floor(8/3) давал
// высоту 2 на три ряда — снизу оставались две пустые полосы.
function retile() {
  const n = panes.length;
  if (!n) return;
  const box = $('panes');
  const aspect = (box.clientWidth || 1) / (box.clientHeight || 1);
  let cols = 1, best = Infinity;
  for (let k = 1; k <= Math.min(n, COLS); k++) {
    const rows = Math.ceil(n / k);
    const tail = n - k * (rows - 1);   // окон в последнем ряду, он бывает неполным
    const off = (wide) => Math.abs(Math.log(aspect * rows / wide / CELL));
    // Худшая клетка, а не средняя: неполный ряд растягивается на всю ширину, и его окна
    // выходят вдвое шире остальных. Средняя такой перекос прощала — шесть окон ложились
    // 4 + 2 вместо ровных 3 + 3, потому что четыре правильные клетки перевешивали две
    // кривые. Минимакс выбирает раскладку, где нет ни одного окна не в масть.
    const worst = Math.max(off(k), off(tail));
    if (worst < best) { best = worst; cols = k; }
  }
  cols = Math.max(cols, Math.ceil(n / ROWS));   // рядов больше, чем клеток, не бывает
  const rows = Math.ceil(n / cols);
  // Границы долями от сетки, а не шагом в целых клетках: остаток от 12 и 8 раздаётся
  // соседям, и правый край с нижним заняты до конца.
  const edge = (i, k, total) => 1 + Math.round(i * total / k);
  panes.forEach((x, i) => {
    const row = Math.floor(i / cols);
    // В последнем ряду окон может быть меньше — растягиваем их на всю ширину, иначе
    // справа зияет дыра в те самые клетки, которых не хватило.
    const wide = row === rows - 1 ? n - cols * row : cols;
    const at = i - cols * row;
    x.c = edge(at, wide, COLS); x.w = edge(at + 1, wide, COLS) - x.c;
    x.r = edge(row, rows, ROWS); x.h = edge(row + 1, rows, ROWS) - x.r;
    x.prev = null;
    applyGeom(x);
    drawZoom(x);
  });
}
// --- place:end ---

function drawZoom(p) {
  const el = document.getElementById('pane-' + p.pane);
  const btn = el?.querySelector('.max');
  if (!btn) return;
  el.classList.toggle('zoomed', !!p.prev);
  btn.title = p.prev ? 'вернуть прежний размер' : 'во весь экран';
}

// --- front:begin ---
// Какое окно впереди — переживает F5. Класс `act` даёт слой поверх соседей, но живёт
// только в DOM: после перезагрузки его не оставалось ни у кого, и передним назначалось
// `panes[0]`, то есть последнее открытое (новое окно кладётся `unshift`). Поднял мышью
// окно постарше, нажал F5 — вперёд выходило чужое.
const rememberFront = (pane) => localStorage.setItem('front', pane || '');
// Фолбэки по убыванию: запомненное окно, развёрнутое, первое в списке. Запомненное
// могли закрыть, а ключа может не быть вовсе — оба случая обычные, не ошибка.
function frontPane(list, saved) {
  return list.find(x => x.pane === saved) || list.find(x => x.prev) || list[0] || null;
}
// --- front:end ---

// --- raise:begin ---
// Два действия, а не одно. `raise` кладёт окно поверх соседей — это нужно и человеку, и
// отрисовке. `focus` вдобавок передаёт ему разворот — это только жест человека.
//
// Пока они были одной функцией, восстановление после F5 перетасовывало развёрнутое:
// `drawPane` поднимает каждое окно, значит разворот переезжал с панели на панель и
// оставался на последней нарисованной — на телефоне это низ стопки. Свёрнутый в
// заголовок сосед обрывал цепочку совсем: отдать ему разворот нельзя, а снять с
// предыдущего уже успели.
function raise(el, keep) {
  document.querySelectorAll('#panes section.act').forEach(s => s.classList.remove('act'));
  el.classList.add('act');
  rememberFront(panes.find(x => 'pane-' + x.pane === el.id)?.pane);
  // Подняли окно — значит увидели его ответ. Снимаем здесь, а не по клику в лог: подъём
  // случается от любого касания окна, и другого определения «посмотрел» у нас нет.
  // Кроме касания пальцем (`keep`): там метку снимает click, см. `wirePane`.
  if (!keep) el.classList.remove('ready', 'bad');
}

// Разворот переезжает на то окно, с которым работают: кликнул сессию в сайдбаре — она
// открылась во весь экран поверх прежней, а прежняя вернулась в свою клетку под ней.
// Развёрнута всегда ровно одна панель. Стопку развёрнутых не держим: её не видно, и
// сколько их под верхним окном — не узнать.
// Само развёрнутое от касания не сворачивается: сравниваем элементы, а не панели.
// Свёрнутому в заголовок разворот не отдаём — эти состояния взаимоисключающие.
function focus(el, keep) {
  let moved = false;
  for (const x of panes) {
    if (!x.prev) continue;
    const other = document.getElementById('pane-' + x.pane);
    if (other && other !== el) { zoom(x); moved = true; }
  }
  if (moved) {
    const to = panes.find(x => 'pane-' + x.pane === el.id);
    if (to && !to.prev && !to.roll) zoom(to);
    save();
  }
  raise(el, keep);
}
// --- raise:end ---

// Одна механика на перенос и на растягивание: и то и другое меняет прямоугольник панели
// в клетках. `edge` пуст для переноса, иначе содержит буквы сторон, за которые тянут.
// Pointer events, а не HTML5 drag-and-drop: последний в Safari работает через пень-колоду,
// а пальцем не работает вообще.
function wireGrab(p, el, node, edge) {
  node.onpointerdown = (e) => {
    // Кнопки и ссылки в заголовке («стоп», «×», «скачать») не должны запускать перенос:
    // preventDefault ниже съедает их click. Ссылку сюда добавили не сразу, и скачивание
    // молча не работало — жест переноса отменял переход по ней.
    if (e.button || e.target.closest('button, a')) return;
    // На узком экране сетка перебита `!important`, и перенос там ничего не двигал —
    // зато молча писал новые `c`/`r` в панель, и перекос вылезал на большом экране.
    // Проверяем в момент жеста, а не при создании: окно поворачивают и меняют размер.
    if (NARROW.matches) return;
    e.preventDefault();
    node.setPointerCapture(e.pointerId);
    focus(el);
    if (!edge) node.classList.add('moving');
    const from = { x: e.clientX, y: e.clientY, c: p.c, r: p.r, w: p.w, h: p.h };
    const step = { x: colStep(), y: rowStep() };

    node.onpointermove = (ev) => {
      const dc = Math.round((ev.clientX - from.x) / step.x);
      const dr = Math.round((ev.clientY - from.y) / step.y);
      if (!edge) {
        p.c = clamp(from.c + dc, 1, COLS - p.w + 1);
        p.r = clamp(from.r + dr, 1, ROWS - p.h + 1);
      } else {
        if (edge.includes('e')) p.w = clamp(from.w + dc, MINW, COLS - p.c + 1);
        if (edge.includes('s')) p.h = clamp(from.h + dr, MINH, ROWS - p.r + 1);
      }
      applyGeom(p);  // панель переставляется по клеткам сразу, а не после отпускания
    };

    node.onpointerup = node.onpointercancel = () => {
      node.onpointermove = null;
      node.classList.remove('moving');
      // Окно подвинули руками — возвращать из разворота уже некуда.
      if (p.prev) { p.prev = null; drawZoom(p); }
      save();
    };
  };
}

// Один угол вместо восьми ручек: остальные стороны ловили курсор на пути к тексту и
// к кнопкам, а тянуть панель хватает и правого нижнего угла.
const EDGES = ['se'];

function wireHandles(p, el) {
  wireGrab(p, el, el.querySelector('header'), '');
  for (const edge of EDGES) {
    const h = document.createElement('div');
    h.className = 'h h-' + edge;
    el.append(h);
    wireGrab(p, el, h, edge);
  }
}

function addPane(p) {
  // Сессия уже открыта — не вторая панель, а подъём той, что есть. Раньше клик по
  // строке списка тут молча заканчивался, и это читалось как «кнопка не работает».
  const open = p.session && panes.find(x => x.session === p.session);
  if (open) {
    const el = document.getElementById('pane-' + open.pane);
    if (el) { focus(el); el.scrollIntoView({ block: 'nearest' }); }
    return;
  }
  if (p.session) { done.delete(p.session); saveMarks(); }
  p.w = p.w || W; p.h = p.h || H;
  p.hue = p.hue ?? freeHue();
  // В начало, а не в конец: порядок массива — это и есть порядок раскладки, и новое
  // окно встаёт слева-сверху, а прежние сдвигаются. Искать взглядом, куда оно упало,
  // не нужно.
  panes.unshift(p);
  // Новое окно перекладывает все: экран занят целиком, и третье на широком мониторе
  // встаёт колонкой справа, а не четвертью в углу. Подбор свободного места, стоявший
  // тут раньше, оставлял пустоты и всё равно кончался общей раскладкой на пятом окне.
  // Цена известна: расставленное руками новое окно сбрасывает. Восстановленные из
  // localStorage панели уже несут свои клетки и сюда не попадают.
  // Пока что-то развёрнуто, раскладывать нечего: новое окно сейчас заберёт разворот
  // себе, а `retile` стёр бы `prev` у всех и вернул сетку вместо полного экрана.
  // Клетки новой панели раздаст `fit` — в них она и вернётся из разворота.
  if (!p.c && !panes.some(x => x.prev)) retile();
  save();
  drawPane(p);
  // Разворот отдаём здесь, а не в `drawPane`: открыть сессию — жест, а через `drawPane`
  // идёт ещё и восстановление после F5, где передавать нечего и некому.
  const el = document.getElementById('pane-' + p.pane);
  if (el) focus(el);
  markList();
}

function closePane(p) {
  // Цвет отдаём строке: панели больше нет, а мигать закрытая сессия обязана тем же.
  if (p.session) { hues[p.session] = p.hue ?? HUE0; saveMarks(); }
  unwatch(p);
  panes = panes.filter(x => x.pane !== p.pane);
  // Закрытое окно оставляло дыру: добавление перекладывает всех с прошлой правки, а
  // закрытие — нет. Раскладка до `save()`, чтобы новые клетки уехали тем же вызовом.
  retile();
  save();
  document.getElementById('pane-' + p.pane)?.remove();
  markList();
  $('empty').hidden = panes.length > 0;
}

// Обвязка окна, общая у сессии и файла: секция, шапка с кнопками раскладки и закрытия,
// кнопка у заголовка. Слева в шапке и само тело у них свои. `onTitle` — что делает
// кнопка: у сессии переименование, у файла копирование пути. Сам заголовок на тап не
// отвечает: он же ручка переноса, и случайный тап открывал prompt. Обработчики кнопок
// раскладки вешает `wirePane`, закрытие — вызывающий: у файла оно спрашивает о правках.
function paneShell(p, left, right, body, onTitle) {
  $('empty').hidden = true;
  const el = document.createElement('section');
  el.id = 'pane-' + p.pane;
  el.innerHTML = `
    <header>${left}
      <button class=tile title="разложить окна поровну, без перекрытий">\u25eb\ufe0e</button>
      <button class=max title="во весь экран"></button>
      <button class=foldbar title="свернуть окно в заголовок">▾</button>
      <button class=close title="закрыть окно">×</button>
      ${right}
    </header>${body}`;
  $('panes').append(el);
  el.querySelector('.ren').onclick = onTitle;
  return el;
}

function drawPane(p) {
  // Окно файла — другое тело при той же обвязке. Ветка здесь, потому что через drawPane
  // проходят оба пути: и открытие, и восстановление панелей после F5.
  if (p.file) return drawFile(p);
  const el = paneShell(p, `
      <button class=ren title="переименовать сессию">\u270e\ufe0e</button>
      <span class=who></span>
      <span class=timer></span>
      <button class=handoff hidden title="передать в новую сессию: записать handoff и продолжить с него">\u21e2\ufe0e</button>`, '<i class=ctx></i>', `
    <div class=logbox>
      <div class=pin hidden></div>
      <div class=log></div>
      <button class=down type=button hidden title="к последнему ответу">↓</button>
    </div>
    <div class=queue hidden></div>
    <form>
      <div class=menu hidden></div>
      <div class=clips hidden></div>
      <!-- Поле и подложка подсветки — в своей обёртке, а не прямо в форме. Подложка
           стоит абсолютом, и до карточек её верх отсчитывался от формы: совпадало, пока
           поле было первым в потоке. Строка карточек это ломает, сдвигая поле вниз, а
           подложку оставляя на месте. Обратных кавычек тут быть не может — разметка
           лежит в шаблонной строке JS. -->
      <div class=field>
        <div class=ghost></div>
        <textarea placeholder=" " title="${TOUCH.matches ? 'кнопка ↑ — отправить'
          : 'Enter — отправить, Shift+Enter — перенос строки'}"></textarea>
      </div>
      <div class=bar>
        <label class=clip title="прикрепить файлы">+<input type=file multiple></label>
        <select class=model title="модель этой панели"></select>
        <select class=effort title="усилие модели в этой панели: сколько она думает над ходом">
          <option value="low">low</option><option value="medium">med</option>
          <option value="high">high</option><option value="xhigh">xhigh</option>
          <option value="max">max</option>
        </select>
        <button class=send title="отправить; во время прогона — в очередь">↑</button>
        <button class=stop type=button title="остановить">■</button>
      </div>
    </form>`, () => rename());
  setWho(p, el);
  el.querySelector('.close').onclick = () => closePane(p);
  el.querySelector('.handoff').onclick = () => startHandoff(p);
  // Заголовок окна — то же переименование, что карандаш в списке слева: имя сессии
  // чаще всего хочется поправить, глядя на её ответы, а не на строку списка.
  const rename = async () => {
    if (!p.session) return;   // сессии ещё нет: имя не к чему привязать
    const name = prompt('имя сессии, пустое снимет', p.title || '');
    if (name === null) return;
    await post('api/name', { session: p.session, name });
    p.title = name.trim() || null;
    setWho(p, el);
    save();
    runFind();
  };
  // Лог доводит себя до низа, только пока ты у низа (absorb ниже). Отлистал вверх —
  // и ответ дописывается молча, вернуться было нечем. Кнопку показываем по прокрутке,
  // а после вставки её обновляет absorb: прокрутки там не случается.
  const box = el.querySelector('.log');
  const down = el.querySelector('.down');
  // Действия с окном — разворот, сворачивание, плитка, углы — меняют размер лога, а
  // scrollTop остаётся прежним числом пикселей: текст перетекает, и вид уезжает в
  // середину истории или за её конец, где окно выглядит пустым. Наблюдатель за
  // размером нужен потому, что путей геометрии много (zoom, retile, wireGrab, смена
  // раскладки по ширине), а общее у них одно — этот блок меняет размер.
  // Низ возвращаем только тому, кто у низа и был: отлистанный вверх читает историю.
  // Признак считаем на прокрутке, а не внутри наблюдателя: там размер уже новый, и
  // «был ли внизу» по нему не узнать. Допуск в atEnd — те самые «очень близко к низу».
  // Окошки IN и OUT у шагов раскрываются кликом — делегатом на весь лог, потому что шаги
  // дописываются потоком, и вешать обработчик на каждый пришлось бы в `pour`.
  // Клик, который на деле был выделением текста, окно не трогает: иначе нельзя было бы
  // скопировать кусок вывода, не схлопнув его. Ссылка в IN ведёт по ссылке.
  // Раскрывается только то, что обрезано (`more` ставит `markMore`), и уже раскрытое —
  // чтобы его можно было свернуть. Короткое окошко на клик не отзывается: раскрывать там
  // нечего, а мигнувший курсор обещал бы обратное.
  box.addEventListener('click', (e) => {
    const io = e.target.closest('.io.more, .io.open, .user.more, .user.open');
    if (!io || e.target.closest('a') || String(getSelection())) return;
    io.classList.toggle('open');
  });
  // Шаг раскрылся — меряем его окошки. До этого они не размечены, высота нулевая, и
  // понять, обрезан ли текст, нельзя. `toggle` не всплывает, поэтому перехват.
  box.addEventListener('toggle', (e) => {
    if (e.target.open && e.target.classList?.contains('step')) markMore(e.target);
  }, true);
  let stick = true;   // новое окно открывается у низа
  const pin = el.querySelector('.pin');
  box.onscroll = () => {
    if (!box.clientHeight) return;
    stick = atEnd(box);
    down.hidden = stick;
    showPin(box, pin);
  };
  // Свёрнутое окно прячет лог целиком (`display:none`), и размер обнуляется. Нулевую
  // высоту пропускаем в обе стороны, иначе сворачивание считалось бы уходом вверх и
  // разворот открывал бы начало истории.
  new ResizeObserver(() => { if (stick && box.clientHeight) box.scrollTop = 1e9; }).observe(box);
  down.onclick = () => { box.scrollTop = 1e9; };
  // Отклик в тот же кадр. Пока прогон гаснет, проходит до пяти секунд: `runner.cancel`
  // ждёт две между SIGTERM и SIGKILL, а класс `busy` снимает только tick() раз в три.
  // Всё это время кнопка выглядела ненажатой, и по ней жали второй раз. Состояние
  // снимаем не по ответу сервера, а когда tick увидит, что прогон кончился: ответ
  // приходит раньше, чем claude успевает дописать транскрипт.
  const stop = el.querySelector('.stop');
  stop.onclick = () => {
    if (stop.disabled) return;
    stop.disabled = true;
    el.classList.add('stopping');
    post('api/cancel', { pane: p.pane }).catch(() => {});
  };
  const form = el.querySelector('form');
  const ta = el.querySelector('textarea');
  // Выбор файлов — тот же путь, что у перетаскивания. `value = ''` нужен, чтобы второй
  // выбор того же файла тоже дал событие. Он же очищает `pick.files`, поэтому `attach`
  // копирует список первой строкой — иначе доедет только первый файл.
  const pick = el.querySelector('.clip input');
  pick.onchange = () => { attach(p, pick.files); pick.value = ''; };
  wireClips(p, el);
  drawClips(p);   // после F5 список пуст, но панель могла быть перерисована на лету
  form.onsubmit = (e) => { e.preventDefault(); send(p, ta); };
  // iOS: курсор в конце текста лежит прямо над кнопкой, а у курсора зона захвата шире
  // его самого. Тап по кнопке Safari отдавал полю как перенос курсора, и click не
  // приходил (2026-11-22). preventDefault на touchstart забирает касание у системных
  // жестов, и click после этого не будет — шлём сами на touchend. Отправка на touchend,
  // а не touchstart: только он даёт браузеру жест для запроса уведомлений в send().
  const go = el.querySelector('.send');
  go.addEventListener('touchstart', (e) => e.preventDefault(), { passive: false });
  // blur: preventDefault оставлял фокус в поле, и клавиатура после отправки не уходила.
  go.addEventListener('touchend', (e) => { e.preventDefault(); if (!go.disabled) { ta.blur(); if (window.tapDump) ta.value += window.tapDump(); send(p, ta); } });
  if (location.search.includes('tap')) tapLog();
  wireSlash(p, el, ta);

  const model = el.querySelector('.model');
  fillModels(p, model);
  model.onchange = () => { p.model = model.value; save(); };

  // Усилие живёт в панели рядом с моделью и так же переживает F5. Пустого значения нет:
  // оно читалось как выбранный уровень, хотя означало «флаг не передавать». Новое окно
  // и окно из localStorage без записи берут EFFORT, и в панели написано ровно то, с чем
  // поедет claude.
  const effort = el.querySelector('.effort');
  p.effort = p.effort || EFFORT;
  effort.value = p.effort;
  effort.onchange = () => { p.effort = effort.value; save(); };

  // Файл: перетащить на панель или вставить из буфера. Наружу уходит путь, а не
  // содержимое — claude читает файл сам, ровно как с файлами из Telegram.
  el.ondragover = (e) => { e.preventDefault(); el.classList.add('drop'); };
  el.ondragleave = () => el.classList.remove('drop');
  el.ondrop = (e) => {
    e.preventDefault();
    el.classList.remove('drop');
    attach(p, e.dataTransfer?.files);
  };
  ta.onpaste = (e) => {
    if (e.clipboardData?.files?.length) attach(p, e.clipboardData.files);
  };
  wirePane(p, el);
  // Панель нарисована — можно подписываться. Отсюда, а не из addPane: после F5 панели
  // восстанавливает startup тем же вызовом, и второе место забыли бы синхронизировать.
  watch(p);
}

// Всё, что у окна не зависит от содержимого: место в сетке, цвет, перетаскивание,
// разворот и сворачивание. Вынесено, потому что окон стало два вида — сессия и файл, —
// а отличаются они только телом. Кнопка «закрыть» осталась снаружи: у файла она сначала
// спрашивает про несохранённые правки.
function wirePane(p, el) {
  const fold = el.querySelector('header .foldbar');
  const drawFold = () => {
    el.classList.toggle('rolled', !!p.roll);
    fold.textContent = p.roll ? '▾' : '▴';
    fold.title = p.roll ? 'развернуть окно' : 'свернуть окно в заголовок';
  };
  // Свёрнутое и развёрнутое — состояния взаимоисключающие, и держит это здесь, а не
  // вёрстка. Вместе они дают окно из одного заголовка, которому на телефоне положено
  // лежать в сетке, а Safari оставляет его в слое от прежнего `position:fixed` — оно
  // накрывает сайдбар и соседей. Развернуть свёрнутое значит показать его целиком,
  // свернуть развёрнутое — вернуть в сетку.
  // Раскладка глобальная: кнопка в любой шапке кладёт в сетку все окна разом. Жила в
  // сайдбаре и переехала сюда 2026-09-21 — это действие над окнами, и место ему среди
  // кнопок окна, а не среди списка сессий.
  el.querySelector('header .tile').onclick = () => { retile(); save(); };
  const max = el.querySelector('header .max');
  max.onclick = () => {
    if (p.roll) { p.roll = false; drawFold(); }
    zoom(p); save(); focus(el);
  };
  // Флаг лежит в самой панели, а она целиком уходит в localStorage — свёрнутая
  // остаётся свёрнутой и после F5, как остаётся её место в сетке.
  fold.onclick = () => {
    p.roll = !p.roll;
    if (p.roll && p.prev) zoom(p);
    save(); drawFold();
  };
  // Панель могла уйти в localStorage ещё в обоих состояниях разом — распрямляем при
  // первой же отрисовке, иначе она так и висит развёрнутой полоской заголовка.
  if (p.roll && p.prev) { p.roll = false; save(); }
  drawFold();
  el.style.setProperty('--hue', p.hue ?? HUE0);
  el.querySelector('header').classList.add('grip');
  wireHandles(p, el);
  // Пальцем метку «готово» снимаем по click, а не в момент касания. У свёрнутого окна
  // она прячет карандаш, и Safari на iOS, увидев, что касание открыло скрытое, считает
  // тап наведением и click не шлёт: «во весь экран» срабатывал только со второго тапа
  // (2026-11-21). Click приходит и на прокрутку не срабатывает — метка ждёт тапа.
  el.onpointerdown = (e) => focus(el, e.pointerType === 'touch');
  el.addEventListener('click', () => el.classList.remove('ready', 'bad'));
  // Клик по окну ставит курсор в промпт — мышью. Пальцем нет: тап по логу там нужен
  // выделению, а не фокусу, и перехват ломал бы «выделить и скопировать» ровно в том
  // месте, где текст и читают. Поле промпта на телефоне и так под пальцем внизу.
  // Клик по кнопке, полю или ссылке оставляем им, выделение мышью — тоже не рвём.
  el.addEventListener('click', (e) => {
    if (TOUCH.matches) return;
    if (e.target.closest('button, a, input, select, textarea, label, .menu')) return;
    if (!getSelection().isCollapsed) return;
    el.querySelector('form textarea')?.focus();
  });
  fit(p);
  applyGeom(p);
  drawZoom(p);
  // Новое окно — сверху. Без этого оно уходило под активную панель: `act` держит
  // z-index, а порядок в DOM его не перебивает. Только слой: разворот отдаёт `addPane`,
  // потому что это жест, а сюда приходит и восстановление после F5.
  raise(el);
}

// --- files:begin ---
// Окно файла: то же окно сетки, вместо лога и композера — поле правки. Дерево при этом
// остаётся в правом сайдбаре: править код в полосе 280px негде, а окон с файлами нужно
// столько же, сколько с сессиями.
function drawFile(p) {
  const el = paneShell(p, `
      <button class=ren title="копировать путь">\u2750\ufe0e</button>
      <span class=who></span>
      <a class=dl title="скачать файл" download>\u2913</a>`, '', `
    <div class=srcbox><pre class=gut aria-hidden=true></pre><textarea class=edit spellcheck=false wrap=off></textarea></div>
    <img class=view hidden alt="">
    <div class="look body" hidden></div>
    <div class=filebar>
      <button class=look hidden title="исходник или вёрстка">\u25a4\ufe0e</button>
      <button class=save>сохранить</button>
      <button class=reread title="перечитать с диска">↻</button>
      <span class=state></span>
    </div>`, () => copyPath());
  const who = el.querySelector('.who');
  const ta = el.querySelector('.edit');
  // Номера строк: перенос выключен (`wrap=off`), поэтому строка текста — это строка
  // колонки. Пересчёт только при смене числа строк, прокрутка повторяет поле.
  const gut = el.querySelector('.gut');
  let rows = 0;
  const nums = () => {
    const n = ta.value.split('\n').length;
    if (n !== rows) {
      rows = n;
      gut.textContent = Array.from({ length: n }, (_, i) => i + 1).join('\n');
      gut.style.minWidth = String(n).length + 'ch';
    }
    gut.scrollTop = ta.scrollTop;
  };
  ta.onscroll = () => { gut.scrollTop = ta.scrollTop; };
  const state = el.querySelector('.state');
  const save_ = el.querySelector('.save');
  who.textContent = p.file.split('/').pop();
  who.title = p.file;
  const say = (text, bad) => { state.textContent = text; state.classList.toggle('bad', !!bad); };
  // Заголовок окна файла отдаёт полный путь в буфер: его вставляют в промпт соседнего
  // окна, и перенабирать руками — единственное, что тут делали до этой кнопки.
  const copyPath = async () => {
    const was = state.textContent;
    const ok = await copy(p.file);
    say(ok ? 'путь скопирован' : 'буфер недоступен', !ok);
    setTimeout(() => say(was), 1200);
  };

  const view = el.querySelector('.view');
  // `<embed>` создаётся под конкретный PDF и снимается при смене файла. Держать его в
  // разметке скрытым не выходит: WebKit рисует плагин отдельным слоем, `hidden` до него
  // не доходит, и пустой бокс с `flex:1` забирал половину окна в обоих режимах.
  let doc = null;
  const dropDoc = () => { doc?.remove(); doc = null; };
  // Вёрстка markdown рисуется тем же `md()`, что и ответы claude, и лежит в `.body` —
  // иначе к ней пришлось бы писать второй набор стилей для тех же заголовков и списков.
  const look = el.querySelector('div.look');
  const lookBtn = el.querySelector('button.look');
  // Просмотр — это взгляд на файл, а не настройка панели: между окнами не переносится и
  // F5 не переживает. Редактор остаётся главным, поэтому исходник — начальное состояние.
  let shown = false;
  const draw = () => {
    look.innerHTML = shown ? md(ta.value) : '';
    look.hidden = !shown;
    ta.hidden = shown;
    lookBtn.classList.toggle('on', shown);
  };
  lookBtn.onclick = () => { shown = !shown; draw(); };
  // Скачивание идёт по той же ручке, что и картинка: файл уже отдаётся байтами, тут
  // нужен только адрес. `?v=` — версия из `api/file`, иначе браузер вернёт из кеша
  // прежнее содержимое. С телефона это единственный способ забрать файл себе.
  const dl = el.querySelector('.dl');
  dl.download = p.file.split('/').pop();
  let version = null, dirty = false;
  const load = () => get('api/file?path=' + encodeURIComponent(p.file)).then(f => {
    version = f.version;
    const raw = 'api/raw?path=' + encodeURIComponent(p.file) + '&v=' + f.version;
    dl.href = raw;
    // Картинку сервер не читает — отдаёт тип и оставляет тег `<img>` тянуть байты самому.
    // Редактора у неё нет: править png в textarea нечем, и «сохранить» тут только вредит.
    if (f.image) {
      view.src = raw;
      view.hidden = false; ta.hidden = true; save_.hidden = true; dirty = false;
      return say(f.image.replace('image/', '') + ', ' + kb(f.size));
    }
    // PDF рисует сам браузер, редактора у него нет — как и у картинки.
    if (f.pdf) {
      dropDoc();
      doc = document.createElement('embed');
      doc.className = 'doc';
      doc.type = 'application/pdf';
      doc.src = raw;
      look.before(doc);
      ta.hidden = true; save_.hidden = true; dirty = false;
      return say('pdf, ' + kb(f.size));
    }
    dropDoc();
    ta.value = f.text ?? '';
    nums();
    // Кнопка вёрстки только у markdown: у остального её нечем наполнить, а пустая кнопка
    // в строке рядом с «сохранить» читалась бы как сломанная.
    lookBtn.hidden = !/\.(md|markdown)$/i.test(p.file);
    if (lookBtn.hidden) { shown = false; }
    draw();
    // Отказ приходит полем `why`: файл больше мегабайта или не текст. Показываем имя,
    // размер и причину — пустое окно без объяснения читалось бы как поломка.
    ta.readOnly = !!f.why;
    save_.hidden = !!f.why;
    dirty = false;
    say(f.why ? f.why + ', ' + kb(f.size) : kb(f.size));
  }, (e) => { ta.readOnly = true; save_.hidden = true; say('не открыть (' + e + ')', true); });

  // Своя обёртка вместо общего `post`: тут нужен текст ошибки, а не только её код.
  // `:ro`-монтирование отвечает «Read-only file system», и это единственное, что
  // объясняет отказ — например у /root/.claude/CLAUDE.md, он примонтирован на чтение.
  const put = async () => {
    const r = await postJSON('api/file', { path: p.file, text: ta.value, version });
    const body = await r.text();
    if (!r.ok) throw new Error(r.status === 409 ? 'файл изменился на диске, перечитайте' : body);
    version = JSON.parse(body).version;
    dirty = false;
    say('сохранено ' + new Date().toLocaleTimeString());
  };

  ta.oninput = () => { dirty = true; say('не сохранено'); nums(); };
  save_.onclick = () => put().catch(e => say(String(e.message || e), true));
  el.querySelector('.reread').onclick = () => {
    if (dirty && !confirm('Правки не сохранены. Перечитать с диска?')) return;
    load();
  };
  // Ctrl+S привычнее кнопки, а браузерное «сохранить страницу» тут не нужно никому.
  ta.onkeydown = (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === 's') { e.preventDefault(); save_.onclick(); }
  };
  el.querySelector('.close').onclick = () => {
    if (dirty && !confirm('Правки не сохранены. Закрыть окно?')) return;
    closePane(p);
  };
  wirePane(p, el);
  load();
}

const kb = (n) => n < 1024 ? n + ' Б'
                : n < 1048576 ? Math.round(n / 1024) + ' КБ'
                : (n / 1048576).toFixed(1) + ' МБ';

// Файлы с точки показываем всегда: в /root/.claude половина интересного начинается
// именно с неё. Переключатель тут стоял и не пригодился ни разу — снят 2026-09-21.

async function loadRoots() {
  const list = await get('api/roots');
  const sel = $('root');
  sel.innerHTML = list.map(r => `<option value="${esc(r.path)}">${esc(r.path)}</option>`).join('');
  const saved = localStorage.getItem('root');
  sel.value = list.some(r => r.path === saved) ? saved : (list[0]?.path || '');
  // Каталог с прошлого раза мог исчезнуть вместе с веткой — тогда открываем корень.
  const at = localStorage.getItem('dir');
  const start = at && at.startsWith(sel.value) ? at : sel.value;
  return openDir(start).catch(() => openDir(sel.value));
}

let atDir = '';

async function openDir(path) {
  const data = await get('api/files?path=' + encodeURIComponent(path));
  atDir = data.path;
  localStorage.setItem('dir', data.path);
  drawCrumb(data.path);
  drawTree(data.entries);
}

const treeFail = (e) => { $('tree').innerHTML = '<div class=none>не открыть (' + esc(e) + ')</div>'; };

// Путь от корня кнопками. Выше корня подниматься нечем и не нужно: сервер такой путь
// всё равно отклонит, а в дереве видно только примонтированное.
//
// Корень ищем по самому пути, а не берём выбранный в списке: сервер отвечает путём
// после resolve(), и симлинк уводит в другой корень — `/root/.claude/skills/end` это
// на самом деле `/opt/skills/10-base/end`. Раньше такой путь не совпадал с выбранным
// корнем, `rest` оставался пустым, и от крошек оставалась одна кнопка корня.
// Сравниваем с `/` на конце: иначе `/data` считался бы корнем для `/database`.
function drawCrumb(path) {
  const roots = [...$('root').options].map(o => o.value);
  const root = roots.filter(r => path === r || path.startsWith(r + '/'))
                    .sort((a, b) => b.length - a.length)[0] || $('root').value;
  // Выпадашка идёт следом за путём — иначе она показывает один корень, а дерево стоит
  // в другом, и после перезагрузки страницы место теряется.
  if (root !== $('root').value && roots.includes(root)) {
    $('root').value = root;
    localStorage.setItem('root', root);
  }
  const rest = path.startsWith(root) ? path.slice(root.length).split('/').filter(Boolean) : [];
  let at = root;
  const parts = [`<button data-at="${esc(root)}">${esc(root.split('/').pop() || '/')}</button>`];
  for (const name of rest) {
    at += '/' + name;
    parts.push(`<button data-at="${esc(at)}">${esc(name)}</button>`);
  }
  $('crumb').innerHTML = parts.join('<span> / </span>');
  for (const b of $('crumb').querySelectorAll('button'))
    b.onclick = () => openDir(b.dataset.at).catch(treeFail);
}

function drawTree(entries) {
  $('tree').innerHTML = entries.map(e =>
    `<button class="${e.dir ? 'dir' : ''}" data-path="${esc(e.path)}" data-dir="${e.dir ? 1 : ''}">`
    // Размер первым среди плавающих вправо — он и встаёт к правому краю. Кнопки идут
    // следом, левее: место они держат всегда, видимы только под курсором, и размер от
    // них уезжал бы на полсотни пикселей от края.
    + (e.dir ? '' : `<span class=size>${kb(e.size)}</span>`)
    + `<span class=rm title="удалить">\u2715</span>`
    + `<span class=mv title="переименовать">\u270e\ufe0e</span>`
    + `<span class=cp title="копировать путь">\u2750\ufe0e</span>`
    + esc(e.name) + (e.dir ? '/' : '') + '</button>').join('')
    || '<div class=none>пусто</div>';
  for (const b of $('tree').querySelectorAll('button')) {
    b.onclick = () => b.dataset.dir ? openDir(b.dataset.path).catch(treeFail)
                                    : addPane({ pane: uid(), file: b.dataset.path });
    // Крестик внутри той же кнопки — всплытие обрываем, иначе удаление заодно открывало
    // бы файл. Непустую папку отобьёт сервер: рекурсии у него нет.
    // Путь в буфер: вставить его в промпт — самое частое, что делают с файлом из дерева,
    // и до этой кнопки его собирали по крошкам глазами.
    b.querySelector('.cp').onclick = async (e) => {
      e.stopPropagation();
      const cp = b.querySelector('.cp');
      cp.textContent = await copy(b.dataset.path) ? '\u2713' : '\u2717';
      setTimeout(() => { cp.textContent = '\u2750\ufe0e'; }, 1200);
    };
    // Переименование на месте: каталог не меняется, поэтому из дерева хватает имени.
    // Открытое окно этого файла переезжает вместе с ним — иначе оно осталось бы на
    // пути, которого уже нет, и сказало бы об этом только при сохранении.
    b.querySelector('.mv').onclick = async (e) => {
      e.stopPropagation();
      const was = b.dataset.path.split('/').pop();
      const name = prompt('новое имя', was);
      if (name === null || !name.trim() || name.trim() === was) return;
      const made = await ask('api/mv', { path: b.dataset.path, name: name.trim() },
                             'не переименовать');
      if (!made) return;
      panes.filter(x => x.file === b.dataset.path).forEach(x => {
        x.file = made.path;
        document.getElementById('pane-' + x.pane)?.remove();
        drawPane(x);
      });
      save();
      openDir(atDir).catch(treeFail);
    };
    b.querySelector('.rm').onclick = async (e) => {
      e.stopPropagation();
      if (!confirm('удалить ' + b.dataset.path + '? это навсегда')) return;
      if (!await ask('api/rm', { path: b.dataset.path }, 'не удалить')) return;
      panes.filter(x => x.file === b.dataset.path).forEach(closePane);
      openDir(atDir).catch(treeFail);
    };
  }
}
// --- files:end ---

// Заголовок панели: проект и название сессии. Восьми символов id хватало, чтобы
// отличить панели, но не чтобы вспомнить, о чём сессия. Название приходит с сервера в
// списке сессий, а у новой берётся из первого промпта.
function setWho(p, el) {
  const who = (el || document.getElementById('pane-' + p.pane))?.querySelector('.who');
  if (!who) return;
  const label = p.title ? p.title.slice(0, 48)
                        : (p.session ? p.session.slice(0, 8) : 'новая');
  who.textContent = SOLO ? label : p.project.split('/').pop() + ' · ' + label;
  who.title = p.title || p.session || '';
}

// Поле растёт под текст до потолка из CSS (`max-height`, шесть строк): сбрасываем
// высоту, чтобы scrollHeight пересчитался, и ставим по содержимому — потолок срежет
// CSS. Дальше поле скроллится само.
// Высота поля — по набранному, а не по подсказке. У пустого поля `scrollHeight` считает
// и placeholder, и длинная подсказка растягивала композер до потолка в 240px. Дальше
// браузер подкручивал секцию, чтобы показать поле с фокусом, и шапка уезжала за верхний
// край: у `section` стоит `overflow:hidden`, вернуть её колесом нельзя.
// Где браузер умеет `field-sizing: content` (в CSS у textarea), высоту он держит сам —
// и это не про экономию строк: ручной способ ниже читает `scrollHeight`, то есть на
// каждую букву заставляет пересчитать раскладку всей секции вместе с логом. На длинной
// сессии от этого залипал набор.
const AUTOSIZE = CSS.supports('field-sizing', 'content');

function grow(ta) {
  if (AUTOSIZE) return;
  const hold = ta.placeholder;
  ta.placeholder = '';
  ta.style.height = 'auto';
  ta.style.height = ta.scrollHeight + 'px';
  ta.placeholder = hold;
}

// --- slash:begin ---
// Скиллы для подсказки: один запрос на проект за жизнь вкладки. Список меняется, когда
// человек пишет скилл, — реже, чем жмёт F5, и обновление по таймеру тут было бы опросом
// ради нуля событий.
const skillCache = new Map();
function skillsFor(project) {
  if (!skillCache.has(project)) {
    skillCache.set(project, get('api/skills?project=' + encodeURIComponent(project))
      .catch(() => []));
  }
  return skillCache.get(project);
}

// Слеш-команду claude понимает только в начале промпта — поэтому и меню открывается
// только там: всё до курсора это `/` и слово без пробелов.
const HEAD_RE = /^\/(\S*)$/;
const NAME_RE = /^\/([\w-]+)/;

// Пробел, а не пустая строка: `:placeholder-shown` гасит кнопку отправки на пустом
// поле, и пустой placeholder этому селектору не подходит.
const BLANK = ' ';

// Поле ввода целиком: Enter, автодополнение по `/` и подсветка имени команды.
// Одной функцией, потому что клавиши у них общие — меню забирает Enter себе, и
// разнести это на два обработчика значит спорить за один и тот же `keydown`.
function wireSlash(p, el, ta) {
  const menu = el.querySelector('.menu');
  const ghost = el.querySelector('.ghost');
  let all = [], shown = [], sel = 0;
  skillsFor(p.project).then(list => { all = list; paint(); });

  // Голова строки — то, что слева от курсора. Меню живёт, только пока она совпадает:
  // курсор ушёл в другое место, и подставлять уже некуда.
  const head = () => ta.value.slice(0, ta.selectionStart).match(HEAD_RE);
  const close = () => { menu.hidden = true; };

  // Метку ставим только известному имени. Незнакомое `/фигня` остаётся обычным текстом
  // — это и есть сигнал об опечатке, до отправки, а не после.
  function paint() {
    ta.placeholder = hints.get(p.pane) || BLANK;
    const name = (ta.value.match(NAME_RE) || [])[1];
    ghost.innerHTML = name && all.some(s => s.name === name)
      ? `<mark>/${esc(name)}</mark>` : '';
    ghost.scrollTop = ta.scrollTop;
  }

  function open() {
    const m = head();
    if (!m) return close();
    const q = m[1].toLowerCase();
    shown = all.filter(s => s.name.toLowerCase().includes(q));
    if (!shown.length) return close();
    sel = 0;
    draw();
  }

  function draw() {
    menu.innerHTML = shown.map((s, i) =>
      `<div aria-selected=${i === sel} data-i=${i} title="${esc(s.desc)}">` +
      `<b>/${esc(s.name)}</b> <i>${esc(s.desc)}</i></div>`).join('');
    menu.hidden = false;
  }

  // Подсказку в поле, курсор в конец. Возвращает, случилось ли: зовущие по этому ответу
  // решают, гасить ли своё событие. Отдельной функцией, потому что путей к ней уже два —
  // клавиша и ввод, — и копия разъехалась бы на первой же правке.
  function takeHint() {
    const hint = menu.hidden && !ta.value ? hints.get(p.pane) : null;
    if (!hint) return false;
    ta.value = hint;
    ta.selectionStart = ta.selectionEnd = ta.value.length;
    grow(ta);
    paint();
    return true;
  }

  function accept(i) {
    const rest = ta.value.slice(ta.selectionStart).replace(/^\s+/, '');
    ta.value = '/' + shown[i].name + ' ' + rest;
    ta.selectionStart = ta.selectionEnd = shown[i].name.length + 2;
    close();
    grow(ta);
    paint();
    ta.focus();
  }

  // mousedown, а не click: клик уводит фокус из поля раньше, чем случится выбор, и
  // подставлять было бы уже некуда.
  menu.onmousedown = (e) => {
    const row = e.target.closest('[data-i]');
    if (!row) return;
    e.preventDefault();
    accept(+row.dataset.i);
  };

  // Enter отправляет, перенос строки — с Shift или Alt. Ctrl/Cmd+Enter оставлен: он
  // работал раньше, и пальцы помнят. При открытом меню Enter сначала выбирает команду.
  // На тач-устройстве Enter не отправляет вовсе: модификаторов на экранной клавиатуре
  // нет, и перенос строки набрать было нечем — любой Enter улетал промптом.
  ta.onkeydown = (e) => {
    if (!menu.hidden && head()) {
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        e.preventDefault();
        sel = (sel + (e.key === 'ArrowDown' ? 1 : shown.length - 1)) % shown.length;
        return draw();
      }
      if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); return accept(sel); }
      if (e.key === 'Escape') { e.preventDefault(); return close(); }
    }
    // Серая подсказка после прогона. Tab кладёт её в поле везде, Enter — только на
    // тач-устройствах: клавиши Tab там нет вовсе, а Enter в пустом поле и так не делал
    // ничего. Отправку с него на тач отключает строка ниже, а одинокий перенос строки
    // всё равно срезается при отправке — то есть клавиша свободна ровно в том состоянии,
    // где нужна подсказка, и клавиатура в этот момент уже открыта.
    // Shift и Alt отбиты: к планшету бывает приставлена настоящая клавиатура, и перенос
    // строки на ней набирают именно ими.
    // Отправку оставляем за вторым нажатием: предложение бывает не тем, и одна клавиша
    // до отправки — это слишком коротко.
    const grab = e.key === 'Tab'
              || (e.key === 'Enter' && TOUCH.matches && !e.shiftKey && !e.altKey);
    if (grab && takeHint()) return e.preventDefault();
    if (e.key === 'Enter' && !e.shiftKey && !e.altKey && !TOUCH.matches) { e.preventDefault(); send(p, ta); }
  };
  // Второй заход на ту же подсказку, для экранной клавиатуры. `keydown` выше рассчитан
  // на то, что Return приедет как `key: 'Enter'`, а iOS на софт-клавиатуре этого не
  // обещает: там в `keydown` регулярно приходит `Unidentified`, и ветка не срабатывает.
  // `beforeinput` от способа ввода не зависит — он несёт намерение: `insertLineBreak` и
  // есть «нажали ввод». `insertParagraph` рядом на случай, если Safari назовёт то же
  // самое иначе.
  // Дубля не будет: сработал `keydown` — он отменил ввод, и сюда уже не придёт.
  ta.onbeforeinput = (e) => {
    if (!TOUCH.matches) return;
    if (e.inputType !== 'insertLineBreak' && e.inputType !== 'insertParagraph') return;
    if (takeHint()) e.preventDefault();
  };
  ta.oninput = () => { grow(ta); paint(); open(); };
  // Курсор переехал мышью — меню либо открывается на новом месте, либо закрывается.
  ta.onclick = open;
  ta.onblur = close;
  ta.onscroll = () => { ghost.scrollTop = ta.scrollTop; };
}
// --- slash:end ---

// Кнопка «копировать» у каждого блока кода. Вешаем после вставки и помечаем блок,
// чтобы на следующем опросе не навесить вторую. Текст снимаем до добавления кнопки —
// иначе в буфер попало бы и её собственное слово.
function wireCopy(box) {
  if (!navigator.clipboard) return;  // без HTTPS или в старом браузере кнопки не будет
  // Кроме окошек IN и OUT у шагов. Там кнопка лишняя — текст выделяется мышью, а клик
  // по выделению окошко не схлопывает, — и вредная: пустой OUT рисуется заранее, и
  // обёртка ловила его раньше, чем приходил вывод. Кнопка запоминала пустую строку, а
  // `pour` потом писал текст в обёртку вместо `pre` и стирал её вместе с кнопкой.
  for (const pre of box.querySelectorAll('pre:not([data-copy]):not(.io pre)')) {
    pre.dataset.copy = '1';
    const text = (pre.querySelector('code') || pre).textContent;
    const btn = document.createElement('button');
    btn.className = 'copy';
    btn.type = 'button';
    btn.textContent = 'копировать';
    btn.onclick = async () => {
      btn.textContent = await copy(text) ? 'скопировано' : 'не вышло';
      setTimeout(() => { btn.textContent = 'копировать'; }, 1200);
    };
    // Оборачиваем, а не кладём внутрь: кнопка обязана остаться на месте, когда код
    // листают вбок.
    const box = document.createElement('div');
    box.className = 'codebox';
    pre.replaceWith(box);
    box.append(pre, btn);
  }
}

// Последний ответ прогона — чтобы переслать в Telegram или скопировать. Кнопка стоит в
// строке итога, а ответ — ближайший над ней. Где есть системное меню «поделиться»
// (телефон), открываем его: в нём и Telegram, и «Скопировать». Иначе в буфер. Текст —
// отрисованный, а не markdown: звёздочки Telegram при вставке не понимает.
async function shareAbove(row, btn) {
  let msg = row.previousElementSibling;
  while (msg && !msg.matches('.msg.assistant')) msg = msg.previousElementSibling;
  if (!msg) return;
  // Подписи кнопок у кода попали бы в текст, а спрятанное `innerText` пропускает.
  const extra = [...msg.querySelectorAll('.body button')];
  extra.forEach(b => { b.hidden = true; });
  const text = msg.querySelector('.body').innerText.trim();
  extra.forEach(b => { b.hidden = false; });
  if (navigator.share) {
    try { await navigator.share({ text }); } catch (e) { /* закрыли меню */ }
    return;
  }
  btn.textContent = await copy(text) ? '✓' : '✗';
  setTimeout(() => { btn.innerHTML = SHARE_ICON; }, 1200);
}
// Значок как в iOS: открытый сверху квадрат и стрелка вверх. Глифа такого в шрифтах нет.
const SHARE_ICON = '<svg width="13" height="15" viewBox="0 0 12 14" fill="none" ' +
  'stroke="currentColor" stroke-width="1.1" stroke-linecap="round" stroke-linejoin="round">' +
  '<path d="M4 5H1.5v7.5h9V5H8M6 9V1M3.5 3.5 6 1l2.5 2.5"/></svg>';

// Загрузка файлов по одному: ответ сервера — путь в песочнице, его и дописываем в
// поле ввода. Отдельной строкой, чтобы промпт остался читаемым.
// Отправка файла ходом наружу. `fetch` хода отправки не отдаёт вовсе — только XHR, и
// это единственная причина держать его здесь. На мобильной сети и файле в несколько
// мегабайт без этого кажется, что нажатие вообще не сработало.
function upload(file, onProgress) {
  return new Promise((resolve, reject) => {
    const form = new FormData();
    form.append('file', file);
    const xhr = new XMLHttpRequest();
    xhr.open('POST', 'api/upload');
    // lengthComputable бывает false на потоковом теле — тогда процента просто нет, и
    // строка остаётся на «идёт отправка».
    xhr.upload.onprogress = (e) => onProgress(e.lengthComputable ? e.loaded / e.total : null);
    xhr.onload = () => xhr.status === 200
      ? resolve(JSON.parse(xhr.responseText))
      : reject(new Error(xhr.responseText || ('код ' + xhr.status)));
    xhr.onerror = () => reject(new Error('обрыв связи'));
    xhr.send(form);
  });
}

// --- attach:begin ---
// Выбранные файлы ждут отправки в памяти вкладки, не на сервере. До 2026-10-13 `attach`
// грузил сразу и дописывал в поле путь, который вернул сервер, — передумать было уже
// нельзя: строку из поля убрать можно, а файл оставался лежать в песочнице навсегда.
//
// Карта по панели, а не поле в `panes`: `panes` уезжает в localStorage через `save()`, а
// `File` не сериализуется. Отсюда и цена решения — F5 стирает невыложенные карточки.
// Деться от неё некуда: единственный способ пережить перезагрузку — загрузить, то есть
// ровно то, от чего уходим.
const clips = new Map();

// Значок по типу, текстовыми символами: картинка и всё остальное. Эмодзи тут были бы
// лотереей — на части систем они приезжают цветными и ломают высоту строки.
const chipIcon = (f) => f.type.startsWith('image/') ? '\u25a3\ufe0e' : '\u25a4\ufe0e';

function drawClips(p) {
  const box = document.querySelector('#pane-' + p.pane + ' .clips');
  if (!box) return;
  const files = clips.get(p.pane) || [];
  box.hidden = !files.length;
  box.innerHTML = files.map((f, i) =>
    `<span class=chip title="${esc(f.name)}"><i>${chipIcon(f)}</i>` +
    // `<u>` пустой, пока файл ждёт: размер в карточке не нужен. Место держим под ход
    // отправки — его туда пишет `flushClips`, а пустой узел CSS прячет.
    `<b>${esc(f.name)}</b><u></u>` +
    `<button type=button data-i="${i}" title="убрать">\u00d7</button></span>`).join('');
}

// Снятие делегатом на строке: карточки перерисовываются целиком на каждом изменении, и
// свой обработчик на каждом крестике пришлось бы вешать заново после каждой отрисовки.
function wireClips(p, el) {
  el.querySelector('.clips').onclick = (e) => {
    const i = e.target.closest('button')?.dataset.i;
    if (i === undefined) return;
    const files = clips.get(p.pane) || [];
    files.splice(Number(i), 1);
    if (!files.length) clips.delete(p.pane);
    drawClips(p);
  };
}

// Копия списка, а не сам FileList: он живой, и `pick.value = ''` в обработчике выбора
// очищает его у нас под руками.
function attach(p, files) {
  const add = [...(files || [])];
  if (!add.length) return;
  clips.set(p.pane, [...(clips.get(p.pane) || []), ...add]);
  drawClips(p);
}

// Загрузка перед отправкой. Возвращает пути либо null, если хоть один файл не доехал:
// промпт со ссылками на половину файлов хуже неотправленного — разбираться в нём
// пришлось бы уже по ответу claude.
async function flushClips(p) {
  const files = clips.get(p.pane) || [];
  if (!files.length) return [];
  const box = document.querySelector('#pane-' + p.pane + ' .clips');
  const paths = [];
  for (let i = 0; i < files.length; i++) {
    const chip = box?.children[i];
    const part = chip?.querySelector('u');
    try {
      const { path } = await upload(files[i], (x) => {
        // lengthComputable бывает false — тогда процента нет, и остаётся многоточие.
        if (part) part.textContent = x === null ? '\u2026' : Math.round(x * 100) + '%';
      });
      paths.push(path);
    } catch (e) {
      chip?.classList.add('bad');
      if (part) part.textContent = 'не вышло';
      log(p, `<div class="msg err">файл не загрузился: ${esc(String(e).slice(0, 200))}</div>`);
      return null;
    }
  }
  clips.delete(p.pane);
  drawClips(p);
  return paths;
}
// Пути вложений — в конце промпта, после текста и пустой строки, тем же видом, что у
// подписи к файлу в Telegram (`_prompt` в app.py): у одного бота два входа, и собирать
// промпт они должны одинаково. Claude читает файл по пути, содержимое наружу не уходит.
// В начале пути стояли до 2026-10-13 и ломали слеш-команды: claude узнаёт `/имя` только
// первым словом промпта, и `/refine` с прикреплённой картинкой уходил обычным текстом.
const withPaths = (text, paths) => !paths.length ? text
  : text ? text + '\n\n' + paths.join('\n') : paths.join('\n');
// --- attach:end ---

// Вставка мимо потока: свой промпт и красные строки. Прокрутка тут обязательна —
// без неё длинный промпт уезжал за нижний край, и absorb() дальше считал панель
// «отлистанной вверх» и переставал доводить до низа уже и ответ.
// Полоска контекста. Значение живёт в панели: опрос без новых событий его не присылает,
// а контекст без событий и не меняется.
function setCtx(p, ctx) {
  const bar = document.getElementById('pane-' + p.pane)?.querySelector('.ctx');
  if (!bar || !ctx) return;
  const share = Math.min(1, ctx.used / ctx.window);
  bar.style.width = (share * 100).toFixed(1) + '%';
  bar.classList.toggle('full', share >= CTX_FULL);
  // Доля живёт в панели — её же заливку повторяет строка списка. Источник один: сервер
  // присылает контекст только тем сессиям, что открыты, и считать его закрытым значило
  // бы читать транскрипты всего списка ради полоски, на которую никто не смотрит.
  p.ctx = share;
  markList();
  // Кнопка передачи — когда контекст разросся: меньшее из 300k и 60% окна. И только там,
  // где есть сам скилл: у бота Алеси его нет, и кнопка ушла бы в пустоту.
  const btn = document.getElementById('pane-' + p.pane)?.querySelector('.handoff');
  if (btn) skillsFor(p.project).then((list) => {
    btn.hidden = !(ctx.used >= Math.min(300000, ctx.window * 0.6)
                   && list.some((s) => s.name === 'handoff'));
  });
}

// Передача в новую сессию. Старая пишет handoff, по концу её прогона окно переходит в
// новую сессию, и та первым делом читает файл. Путь берём с сервера — самый свежий
// handoff проекта после нажатия, а не из текста ответа.
// ponytail: состояние в памяти вкладки — F5 посреди передачи оставит её на шаге
// «handoff записан», второй шаг тогда руками: «прочитай <путь> и продолжи».
function sendText(p, text) {
  const ta = document.querySelector('#pane-' + p.pane + ' form textarea');
  if (!ta) return;
  const keep = ta.value;
  ta.value = text;
  return send(p, ta).finally(() => { if (keep && !ta.value) { ta.value = keep; ta.oninput(); } });
}

function startHandoff(p) {
  if (!p.session || p.handoff) return;
  if (!confirm('Записать handoff и продолжить в новой сессии? Старая останется в списке.')) return;
  p.handoff = { since: Date.now() / 1000, seen: false };
  sendText(p, '/handoff');
}

async function finishHandoff(p) {
  const h = p.handoff;
  p.handoff = null;
  let path = null;
  try {
    path = (await get('api/handoff?' + new URLSearchParams({ project: p.project, since: h.since - 5 }))).path;
  } catch (e) { /* ниже — та же строка, что и при пустом ответе */ }
  if (!path) return log(p, '<div class="msg err">handoff не записал файл — окно осталось в этой сессии</div>');
  // Новая сессия — как у `/clear`: без id сервер заведёт её сам, а `send` переключит окно.
  // Лог старой стираем: иначе новая дописывается под ней, и окно листает всю историю.
  // Имя переносим на сервер: локальное `p.title` перетёр бы `syncTitles` названием
  // из первого промпта «прочитай … и продолжи».
  const title = p.title;
  p.session = null;
  const box = document.querySelector('#pane-' + p.pane + ' .log');
  if (box) box.innerHTML = '';
  await sendText(p, `прочитай ${path} и продолжи`);
  if (title && p.session) post('api/name', { session: p.session, name: title }).catch(() => {});
}

// Лимиты подписки. Место — низ списка, а не шапка панели: лимит общий на аккаунт,
// и в каждом окне это была бы одна и та же полоска. Значения приезжают со статусом,
// перерисовываем только когда они правда сменились — раз в минуту, а не раз в тик.
// Возраст чисел словами. Полоски переживают рестарт бота и живут в базе, поэтому
// «только что» и «час назад» надо различать: при протухшем токене или сбое API числа
// остаются на экране, и без подписи они выглядят свежими.
// Сколько осталось до сброса лимита. Дата сброса приходит с каждой полоской и до сих
// пор лежала только в подсказке — до неё не дотянуться ни пальцем, ни взглядом, а это
// главное число после самого процента: упёрся в лимит и решаешь, ждать или менять план.
// Пустая строка тут значит «нечего показать», и до 2026-09-30 она значила это сразу для
// двух разных случаев: даты нет и дата прошла. Второй печатался как «время сброса
// неизвестно» — на данных, где срок как раз известен и как раз истёк. Прошедшее теперь
// отдаётся отдельным значением, а зовущий сам решает, что сказать.
const GONE = 'gone';
const until = (iso) => {
  const sec = (new Date(iso) - Date.now()) / 1000;
  if (!iso || isNaN(sec)) return '';
  if (!(sec > 0)) return GONE;
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60);
  return h >= 24 ? `${Math.floor(h / 24)}д ${h % 24}ч` : h ? `${h}ч ${m}м` : `${m}м`;
};

const since = (sec) =>
  sec < 60 ? 'только что'
    : sec < 3600 ? `${Math.floor(sec / 60)} мин назад`
    : sec < 86400 ? `${Math.floor(sec / 3600)} ч назад`
    : `${Math.floor(sec / 86400)} дн назад`;

// Окно входа: две вкладки. Подписка — флоу как у `/login` в Telegram: сервер поднимает
// `claude auth login` в pty, отдаёт ссылку, а код из браузера возвращается второй ручкой.
// Ключ API — любой прокси с API Anthropic; сервер сперва проверяет ключ запросом к
// прокси и только потом пишет его, поэтому отказ показываем в самом окне. Вход один на
// контейнер, поэтому вход из панели — это вход и для бота.
let subStarted = false;
async function startSub() {
  if (subStarted) return;
  subStarted = true;
  const say = $('authsay');
  say.textContent = 'поднимаю вход…';
  $('authurl').removeAttribute('href');
  let started;
  try { started = await post('api/login', {}); }
  catch (e) { subStarted = false; say.textContent = 'не начать вход: ' + e; return; }
  // Ссылка кликабельна и заодно уезжает в буфер: на телефоне вход часто открывают в
  // другом браузере, а не в той же вкладке.
  $('authurl').href = started.url;
  await copy(started.url);
  say.textContent = 'ссылка скопирована';
  $('authcode').focus();
}
// Вход по подписке поднимаем, только когда вкладку показали: на вкладке ключа он никому
// не нужен, а каждый старт отменяет идущий вход.
function showTab(key) {
  $('tabsub').classList.toggle('on', !key);
  $('tabkey').classList.toggle('on', key);
  $('pansub').hidden = key;
  $('pankey').hidden = !key;
  if (key) $('keyurl').focus(); else startSub();
}
// Открывается на том входе, что сейчас активен: по ключу — вкладка ключа.
function doLogin(auth) {
  subStarted = false;
  $('authcode').value = '';
  for (const id of ['keyurl', 'keyval', 'keyhdr']) $(id).value = '';
  $('keysay').textContent = '';
  $('auth').showModal();
  showTab(auth?.kind === 'key');
}
$('tabsub').onclick = () => showTab(false);
$('tabkey').onclick = () => showTab(true);

// Ключ один на контейнер: выход из панели — это выход и для Telegram-бота.
// По ключу API выход — это снять ключ: под ним вернётся подписка, если вход по ней был.
// Вошли ли мы после этого, решает сервер; не вошли — сразу открываем окно входа.
async function doLogout(auth) {
  if (auth?.kind === 'key') {
    if (auth.source === 'env') return alert('Ключ задан в .env инстанса — из панели его не снять.');
    if (!confirm('Отключить ключ API? Вернётся вход по подписке, если он был.')) return;
    const r = await ask('api/key', { key: '' }, 'не снять ключ');
    if (!r) return;
    if (r.env) return alert('Ключ из панели снят, но в .env инстанса задан свой — работает он.');
  } else {
    if (!confirm('Выйти из аккаунта claude? Идущие прогоны оборвутся, бот тоже останется без входа.')) return;
    if (!await ask('api/logout', {}, 'не выйти')) return;
  }
  const st = await fetch('api/status').then(r => r.json()).catch(() => null);
  if (st && (!st.auth?.ok || !st.auth?.renewable)) doLogin(st.auth);
}

$('authno').onclick = () => $('auth').close();
$('keyno').onclick = () => $('auth').close();
$('authok').onclick = async () => {
  const code = $('authcode').value.trim();
  if (!code) return $('authcode').focus();
  $('authsay').textContent = 'проверяю…';
  const r = await ask('api/login/code', { code }, 'не войти');
  if (!r) return;
  $('authsay').textContent = r.ok ? 'вошли' : ('не вышло: ' + (r.detail || '').slice(0, 200));
  // Закрываем только при успехе: текст отказа нужно успеть прочитать.
  if (r.ok) setTimeout(() => $('auth').close(), 900);
};
$('authcode').onkeydown = (e) => { if (e.key === 'Enter') $('authok').click(); };
$('keyok').onclick = async () => {
  const key = $('keyval').value.trim();
  if (!key) return $('keyval').focus();
  $('keysay').textContent = 'проверяю…';
  const r = await postJSON('api/key', { url: $('keyurl').value.trim(), key,
                                        headers: $('keyhdr').value.trim() });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) { $('keysay').textContent = 'не вышло: ' + (body.error || r.status); return; }
  $('keysay').textContent = 'подключено';
  setTimeout(() => $('auth').close(), 900);
};

// --- plan:begin ---
function setPlan(lim, auth) {
  const box = $('plan');
  // Подпись возраста меняется сама по себе, без нового ответа сервера, поэтому входит
  // в ключ сравнения: иначе блок перерисовался бы только раз в две минуты и врал бы
  // «только что» всё это время.
  const label = lim?.at ? since(Date.now() / 1000 - lim.at) : '';
  const j = JSON.stringify(lim || null) + '|' + label + '|' + JSON.stringify(auth || null) +
    '|' + [...(lim?.bars || []), ...(lim?.accounts || []).flatMap(a => a.bars)]
      .map(b => until(b.resets)).join() + '|' + until(lim?.exhausted_until);
  if (box.dataset.j === j) return;
  box.dataset.j = j;
  const bars = (lim?.bars || []);
  const accs = (lim?.accounts || []);
  // Строка ключа стоит всегда, пока про ключ вообще что-то известно. Прятать её, пока всё
  // хорошо, значило показывать кнопку входа ровно в тот момент, когда она впервые
  // понадобилась, — а искать незнакомую кнопку на сломанном ключе поздно. Под цену
  // строки в сайдбаре подогнан текст: в спокойном состоянии это «ключ 6д 9ч», а не
  // фраза на три слова, которую обрезало многоточием.
  const soon = auth?.until ? auth.until * 1000 - Date.now() : 0;
  const need = !!auth && (!auth.ok || !auth.renewable);
  // Сутки, а не двое: прогон обновляет только доступ, срок обновления стоит на месте
  // (проверено 2026-10-02, см. `account.auth`). Жёлтое двое суток подряд перестаёт
  // читаться как срочное, а на вход хватает и одного вечера.
  const warn = !!auth && auth.ok && auth.renewable && soon > 0 && soon < 86400e3;
  // Блок остаётся на экране и без полосок: без ключа лимитов не бывает вовсе, а кнопка
  // входа нужна ровно в этот момент. Раньше он просто прятался.
  if (!bars.length && !accs.length && !auth) { box.hidden = true; return; }
  box.hidden = false;
  // Сроки живут в подсказках, а не в строках. Четыре длительности подряд читались как
  // сплошная лента цифр, а нужна из них в каждый момент одна: остальное — справка, за
  // которой человек наводит мышь. В строке остаётся только то, что меняет решение:
  // проценты у лимитов и состояние у ключа.
  // По ключу API полосок может и не быть (прокси без `/stats`), а хост известен всегда.
  const who = [lim?.email, lim?.plan].filter(Boolean).join(' · ') ||
    (auth?.kind === 'key' ? 'ключ API · ' + auth.host : '');
  const raw = auth?.until ? until(auth.until * 1000) : '';
  const left = raw === GONE ? '' : raw;
  // Кнопка только там, где она нужна: на живом ключе жать её незачем, а без неё строка
  // занимает всю ширину.
  const state = need ? (auth.ok ? 'нужен вход' : 'не авторизован')
              : warn ? 'ключ скоро кончится' : 'ключ активен';
  // Срок тут — дедлайн входа, а не обещание обновления. `рефреш через ...` стояло здесь
  // до 2026-10-02 и читалось наоборот: «скоро само продлится, можно не трогать».
  const hint = auth?.kind === 'key'
               ? (auth.source === 'env' ? 'ключ API из .env инстанса' : 'ключ API из панели')
             : need ? 'обновить ключ нечем — нужен новый вход'
             : left ? `новый вход понадобится через ${left}` : 'ключ активен';
  box.innerHTML =
    `<div class=top><div class=who title="${esc(label ? 'обновлено ' + label : who)}">` +
    `${esc(who)}</div>` +
    (auth ? '<button id=logout title="выйти из аккаунта"><svg viewBox="0 0 24 24" width=14 height=14 fill=none stroke=currentColor stroke-width=2 stroke-linecap=round stroke-linejoin=round><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/></svg></button>' : '') +
    '</div>' +
    (auth ? `<div class="auth${need ? ' hot' : warn ? ' warn' : ''}"` +
            ` title="${esc(hint)}"><em>${esc(state)}</em>` +
            (need || warn ? '<button id=login>войти</button>' : '') + '</div>' : '') +
    // Все подписки пула упёрлись: строка красным над полосками. Без неё отказ выглядел
    // как зависание, а полоска своего аккаунта не говорила, что соседний тоже пуст.
    (lim?.exhausted ? `<div class="auth hot" title="${esc(lim.exhausted)}">` +
      `<em>все подписки исчерпаны</em><span>${esc((l => l && l !== GONE ? '\u21bb ' + l : '')(until(lim.exhausted_until)))}</span></div>` : '') +
    // Пул из нескольких аккаунтов — полоски по каждому, свой отмечен. Иначе по одной
    // своей полоске не понять, есть ли куда переключиться.
    (accs.length ? accs.map((a) => {
      const left = a.blocked_until ? until(a.blocked_until) : '';
      const st = a.blocked_until ? (a.reason === 'token' ? 'токен отклонён' : 'упёрся') +
                 (left && left !== GONE ? ` \u21bb ${left}` : '')
               : a.current ? 'сейчас' : '';
      return `<div class="acc${a.current ? ' cur' : ''}${a.blocked_until ? ' hot' : ''}">` +
        `<em>${esc(a.name)}</em><span>${esc(st)}</span></div>` + a.bars.map(bar).join('');
    }).join('') : bars.map(bar).join(''));
  const btn = box.querySelector('#login');
  if (btn) btn.onclick = () => doLogin(auth);
  box.querySelector('#logout')?.addEventListener('click', () => doLogout(auth));
}

function bar(b) {
    const p = Math.max(0, Math.min(100, b.percent));
    const cls = (b.severity && b.severity !== 'normal') || p >= 90 ? ' hot' : p >= 75 ? ' warn' : '';
    const left = until(b.resets);
    // Прошедший срок — это устаревшие цифры, а не незнание: сервер их уже перезапрашивает
    // (см. `_reset_passed`), и полоска обновится ближайшим тиком.
    const when = left === GONE ? 'сброс уже прошёл, цифры сейчас обновятся'
               : left ? `сброс лимитов через ${left}` : 'время сброса неизвестно';
    // Срок сброса возвращается в строку, как только полоска пожелтела или покраснела.
    // На спокойной это справка, за которой наводят мышь; на тревожной — то самое, ради
    // чего в блок и смотрят, и прятать его туда, куда надо тянуться, незачем.
    return `<div class=lim title="${esc(when)}"><em>${esc(b.name)}</em>` +
      `<span>${cls && left && left !== GONE ? `\u21bb ${esc(left)} · ` : ''}${p}%</span>
      <div class=track><i class="fill${cls}" style="width:${p}%"></i></div></div>`;
}
// --- plan:end ---

// У низа ли лог. Сорок пикселей допуска: докрутить вплотную выходит не всегда, а
// «почти внизу» читается как «внизу» — и дальше лог снова едет за ответом сам.
const atEnd = (box) => box.scrollTop + box.clientHeight >= box.scrollHeight - 40;

// Вниз — только тому, кто внизу и был, ровно как у потока в `absorb`. До 2026-10-15
// прокрутка была безусловной, а сюда пишет и сам тик: итог прогона (`✓ модель · время`),
// ошибку, ответ местной команды. Прогон кончался, пока человек читал историю выше, —
// и лог уезжал у него из-под глаз вниз.
// `force` — для собственного промпта: отправил — значит хочешь видеть, что ушло.
function log(p, html, force) {
  const box = document.querySelector('#pane-' + p.pane + ' .log');
  if (!box) return null;
  const wasEnd = force || atEnd(box);
  box.insertAdjacentHTML('beforeend', html);
  if (wasEnd) box.scrollTop = 1e9;
  return box.lastElementChild;
}

// --- queue:begin ---
// Ждущие промпты — своей полосой между логом и композером, в порядке выполнения.
//
// Место выбрано после двух неудачных: внутри лога блок приходилось делать липким и
// возвращать в конец на каждом тике, потому что ответы дописываются после него — он
// скакал и вставал посреди истории, а `pour` терял группировку инструментов (она идёт
// по последнему элементу лога). Абсолютом поверх лога он закрывал последние строки и
// спорил с кнопкой «вниз» за тот же край.
//
// Здесь скакать нечему по устройству: `section` — колонка, `.logbox` в ней `flex:1`,
// значит полоса занимает свою высоту, а лог ужимается сам. Ни абсолютного
// позиционирования, ни измерений высоты, ни перекрытий.
//
// По смыслу место тоже верное: ждущий промпт ещё не история, он между набранным и
// отправленным.
//
// Содержимое целиком с сервера: до 2026-10-05 его рисовала вкладка из своей памяти, и
// перезагрузка стирала очередь с экрана, хотя промпты оставались в работе.
function drawQueue(p, texts) {
  const q = document.querySelector('#pane-' + p.pane + ' > .queue');
  if (!q) return;
  q.hidden = !texts.length;
  // Перерисовываем только по смене состава: внутри блока выделяют текст, и замена узлов
  // на каждом тике сбрасывала бы выделение.
  const key = JSON.stringify(texts);
  if (q.dataset.j === key) return;
  q.dataset.j = key;
  q.innerHTML = texts.map(t => `<div class="msg user pending">${linkify(esc(t))}</div>`)
    .join('');
}
// --- queue:end ---

async function send(p, ta) {
  const text = ta.value.trim();
  const waiting = (clips.get(p.pane) || []).length;
  if (!text && !waiting) return;
  // Кнопку гасим на время загрузки: без этого второе нажатие отправляет промпт дважды,
  // а файлы грузит по второму разу — `flushClips` уже идёт по тому же списку.
  const btn = document.querySelector('#pane-' + p.pane + ' .send');
  if (btn) btn.disabled = true;
  const paths = await flushClips(p);
  if (btn) btn.disabled = false;
  if (paths === null) return;   // файл не доехал, промпт остаётся в поле целым
  const prompt = withPaths(text, paths);
  if (!prompt.trim()) return;
  ta.value = '';
  // Подсказку снимаем до перерисовки: она была про прошлый прогон, а начался новый.
  hints.delete(p.pane);
  ta.oninput();  // не только высота: с текстом уходит подсветка команды и подсказка
  // Момент отправки — единственный жест пользователя, на котором браузер позволяет
  // спросить разрешение. На загрузке страницы Safari и Chrome такой запрос игнорируют.
  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission().catch(() => {});
  }
  // Пузырь печатаем до запроса: ответ на отправку ждёт id сессии до полутора минут, и
  // без него панель всё это время выглядела бы проглотившей промпт. Узлы кладём в запись
  // эха — снимет их `absorb`, когда тот же промпт приедет из транскрипта на своё место.
  //
  // Куда печатаем — по тому, занято ли окно (2026-10-16). До этого копия всегда шла в лог
  // с классом очереди: у занятого окна промпт мелькал в окне и прыгал в блок очереди под
  // ним, у свободного — стоял в окне бледным обрезанным блоком очереди, хотя уже
  // выполнялся. Занято — сразу в блок очереди, где ему и место; блок перерисуется с
  // сервера на ближайшем тике (ключ сравнения сбрасываем, иначе при совпавшем составе
  // копия осталась бы там навсегда). Свободно — обычным промптом в лог: он и выполняется.
  const pane = document.getElementById('pane-' + p.pane);
  const q = pane?.classList.contains('busy') && pane.querySelector(':scope > .queue');
  let line;
  if (q) {
    q.hidden = false;
    delete q.dataset.j;
    q.insertAdjacentHTML('beforeend', `<div class="msg user pending">${linkify(esc(prompt))}</div>`);
    line = q.lastElementChild;
  } else {
    line = log(p, `<div class="msg user"><div class=txt>${linkify(esc(prompt))}</div></div>`, true);
    if (line) markMore(line);
  }
  const echo = { text: norm(prompt), at: Date.now(), nodes: [line] };
  echoes.set(p.pane, [...(echoes.get(p.pane) || []), echo]);
  try {
    const r = await post('api/prompt', { pane: p.pane, project: p.project,
      session: p.session || null, prompt, model: p.model || null,
      effort: p.effort || null });
    // Панель занята: промпт принят и ждёт. Сессию, если она ещё не заведена, панель
    // подберёт в tick() из /api/status — к ответу на отправку её просто нет.
    //
    // Локальную копию снимаем: ждущие промпты рисует блок очереди, а он берёт их с
    // сервера. Один источник на всё — иначе после F5 строки исчезали, а до F5 их было
    // две. Запись в `echoes` остаётся без узлов: она ещё нужна, чтобы снять дубль,
    // когда тот же текст приедет из транскрипта.
    // `tick()` тут же, не дожидаясь своих трёх секунд: без него промпт пропадал бы с
    // экрана на этот промежуток.
    if (r.queued) {
      echo.nodes.forEach(n => n?.remove());
      echo.nodes = [];
      tick();
      return;
    }
    if (!r.session) { log(p, '<div class="msg err">claude не отдал id сессии</div>'); return; }
    if (r.session !== p.session) {
      // Новая сессия: id придумал claude, панель дочитывает уже созданный транскрипт.
      // Название берём из промпта — сервер даст своё только при следующем обновлении
      // списка, а подпись нужна сразу.
      // Сравнение с прежним id, а не проверка на пустоту: `/clear` начинает новую
      // сессию у живой панели, и без этого она осталась бы читать старый транскрипт,
      // а ответы уходили бы в тот, которого никто не видит.
      p.session = r.session; p.next = 0;
      p.title = p.title || prompt.slice(0, 60);
      save();
      watch(p);
      setWho(p);
      loadTree().catch(() => {});
    }
  } catch (code) {
    // Промпт до claude не доехал, значит из транскрипта он не вернётся. Оставленная
    // запись в `echoes` встала бы в голову очереди навсегда, и каждый следующий промпт
    // этой панели печатался бы дважды — локально и из транскрипта.
    // Снимаем одну запись, а не все совпадения: тот же текст мог быть отправлен и
    // раньше, успешно, и его эхо в очереди законное.
    // Свою запись знаем в лицо: сравнение по тексту снимало бы и чужую с тем же текстом,
    // а прежняя внутренняя `text = norm(prompt)` затеняла набранное — в поле возвращался
    // промпт с путями вложений и склеенными в одну строку переносами.
    const queue = echoes.get(p.pane) || [];
    const at = queue.indexOf(echo);
    if (at >= 0) queue.splice(at, 1);
    if (!queue.length) echoes.delete(p.pane);
    // Текст возвращаем только в пустое поле: за время запроса (до 90 секунд ожидания
    // id сессии) человек мог начать набирать следующий, и затирать его нельзя. Тогда
    // строка в логе остаётся — иначе промпт исчез бы совсем, откуда его не скопировать.
    // В поле возвращаем набранное, без путей: файлы уже загружены и лежат в песочнице,
    // второй отправкой их грузить незачем, а строки с путями человек не писал.
    const back = !ta.value;
    if (back) { ta.value = text; ta.oninput(); line?.remove(); }
    log(p, `<div class="msg err">не отправилось (${esc(code)})` +
           `${back ? ', промпт вернулся в поле' : ''}</div>`);
  }
}

// Маркеры md:begin/md:end нужны tests/test_markdown.py: скрипт целиком в node не
// запустить, он с первой строки лезет в document и localStorage. Поэтому маркер стоит
// на своей строке — всё, что после него, уходит в тест как есть.
// --- md:begin ---
// Подмножество markdown своими руками. Библиотеку не тянем: сорок строк регулярок
// закрывают то, чем claude на самом деле пишет, а marked.js — это сорок килобайт в образ
// плюс версия, которую надо обновлять.
//
// Порядок обязателен: сначала вынимаем блоки кода в ящик, потом экранируем, и только
// потом правила разметки. Экранирование ДО вставки своих тегов — единственная тут защита:
// текст пришёл от claude и может содержать что угодно, включая теги скриптов.
// (Слово «script» в угловых скобках тут не пишем: страница режется по нему в тестах.)
//
// Разделитель ящика — символ из приватной зоны Unicode: в обычном тексте его не бывает,
// в отличие от любой печатной пары вроде @@.
//
// ponytail: таблицы только простые — труба внутри `код` считается разделителем колонок.
// Начнёт калечить вывод — вендорить marked.js в образ, а не наращивать регулярки.
const BOX = '\uE000';

function md(src) {
  const box = [];
  const stash = (html) => BOX + (box.push(html) - 1) + BOX;

  let t = String(src).replace(/```[^\n]*\n?([\s\S]*?)```/g,
    (_, body, at, all) => stash(codeBlock(body, fenceIndent(all, at))));
  t = esc(t);

  // Таблица: строка заголовка, строка-разделитель, дальше данные.
  t = t.replace(/^\|(.+)\|[ \t]*\n\|[ \t:|-]+\|[ \t]*\n((?:\|.*\|[ \t]*\n?)*)/gm,
    (_, head, rows) => {
      const cells = (line, tag) => line.split('|').slice(1, -1)
        .map(c => `<${tag}>${inline(c.trim())}</${tag}>`).join('');
      const body = rows.trimEnd().split('\n').filter(Boolean)
        .map(r => `<tr>${cells(r, 'td')}</tr>`).join('');
      return stash(`<table><tr>${cells('|' + head + '|', 'th')}</tr>${body}</table>`);
    });

  t = t.replace(/^(#{1,6}) +(.*)$/gm,
    (_, h, txt) => `<h${h.length}>${inline(txt)}</h${h.length}>`);
  t = t.replace(/^&gt; ?(.*)$/gm, (_, txt) => `<blockquote>${inline(txt)}</blockquote>`);

  // Список целиком, вместе с вложенным и продолжениями пунктов. В ящик, как таблицу:
  // готовый html внутри, и разбивка на абзацы ниже не заглянет внутрь. Без этого её
  // нежадный поиск закрывающего тега останавливался на первом `</ul>` — то есть на
  // конце вложенного списка, а не внешнего.
  t = t.replace(LIST_RE, (m) => stash(list(m)));

  t = inline(t);

  // Одиночный перевод строки — перенос, а текст между блоками заворачивается в <p>.
  // Абзац тут не про отступы: голый текстовый узел рядом с блочным соседом (список,
  // таблица) образует анонимный блок, а WebKit в таком блоке не красит ::highlight —
  // ровно одно попадание поиска оставалось неподсвеченным при верном счётчике.
  // Заодно уходят переносы вокруг блоков: пустая строка между списком и текстом
  // раньше убиралась отдельной парой регулярок, теперь её просто нечему создать.
  t = t.replace(/\n/g, '<br>');
  t = t.split(/(<(?:h[1-6]|ul|ol|blockquote)\b[\s\S]*?<\/(?:h[1-6]|ul|ol|blockquote)>|\uE000\d+\uE000)/)
    .map((part, i) => {
      if (i % 2) return part;                              // сам блок, как есть
      const run = part.replace(/^(?:<br>)+|(?:<br>)+$/g, '');
      return run ? '<p>' + run + '</p>' : '';
    }).join('');

  // Ящик распаковываем последним: внутри него готовый HTML, правила его не касались.
  // Рекурсивно: ящики бывают вложены — блок кода в пункте списка прячется первым, а
  // потом весь список уходит в ящик вместе с его заглушкой. В один проход внутренняя
  // оставалась на экране символом `\uE000` с номером (2026-10-15). Зациклиться нечему:
  // ящик ссылается только на те, что положены раньше него.
  const unbox = (s) => s.replace(new RegExp(BOX + '(\\d+)' + BOX, 'g'), (_, i) => unbox(box[+i]));
  return unbox(t);
}

// Отступ, на который сдвинут открывающий ```: пробелы от начала его строки до него.
// Блок внутри пункта списка claude пишет с отступом пункта, и этот отступ — разметка,
// а не часть кода. Ищем его по тексту перед совпадением, а не в самой регулярке
// блока: так ловится ровно то же, что ловилось раньше, включая ``` посреди строки —
// у такого отступа нет, и код не трогается.
function fenceIndent(all, at) {
  const lead = all.slice(all.lastIndexOf('\n', at - 1) + 1, at);
  return /^ *$/.test(lead) ? lead.length : 0;
}

// Тело блока кода. Снимаем с каждой строки не больше `indent` пробелов — ровно отступ
// открывающего ```, как в CommonMark. Не общий отступ всех строк: блок верхнего уровня,
// где весь код сдвинут (кусок тела метода), остаётся как был. Хвост из пустых строк и
// строк из одних пробелов уходит: перед закрывающим ``` в пункте стоит отступ пункта, и
// он рисовался лишней пустой строкой под кодом (2026-10-15).
// Ссылки в коде кликабельны: claude кладёт в блок адреса, чтобы их было удобно
// скопировать, — теперь их можно и открыть. Кнопка «копировать» берёт текст, не
// разметку, поэтому копирует тот же адрес.
function codeBlock(body, indent) {
  const cut = new RegExp('^ {0,' + indent + '}');
  const lines = body.split('\n').map(l => indent ? l.replace(cut, '') : l);
  while (lines.length && !lines[lines.length - 1].trim()) lines.pop();
  return '<pre><code>' + linkify(esc(lines.join('\n'))) + '</code></pre>';
}

// Блок списка: начинается строкой с маркером, дальше — такие же строки, строки с
// отступом (продолжение пункта или вложенный пункт) и пустые строки перед отступом.
// До 2026-09-29 маркер искался только в нулевой колонке, и любая отступленная строка
// рвала список на куски: вложенный пункт выпадал абзацем с видимым дефисом, а `<ol>`
// начинался заново и сбрасывал нумерацию на единицу.
const LIST_RE = new RegExp(
  '^[ \\t]*(?:[-*]|\\d+[.)])[ \\t]+.*(?:\\n|$)' +
  '(?:^[ \\t]*(?:[-*]|\\d+[.)])[ \\t]+.*(?:\\n|$)' +
  '|^[ \\t]+\\S.*(?:\\n|$)' +
  '|^[ \\t]*\\n(?=[ \\t]+\\S))*', 'gm');

// Глубже claude не пишет, а кривой отступ не должен строить дерево на сто уровней.
const LIST_MAX = 4;

function list(block) {
  const flat = [];
  for (const line of block.replace(/\n+$/, '').split('\n')) {
    const m = line.match(/^([ \t]*)(?:[-*]|(\d+)[.)])[ \t]+(.*)$/);
    // Таб считаем за два пробела: важен порядок отступов между собой, а не их размер.
    if (m) flat.push({ pad: m[1].replace(/\t/g, '  ').length,
                       ordered: m[2] !== undefined, lines: [m[3]], kids: [] });
    else if (line.trim() && flat.length) flat[flat.length - 1].lines.push(line.trim());
  }
  if (!flat.length) return '';

  // Стек предков по возрастанию отступа: пункт с меньшим или равным отступом закрывает
  // всё, что глубже, и встаёт соседом.
  const root = [], stack = [];
  for (const it of flat) {
    while (stack.length && it.pad <= stack[stack.length - 1].pad) stack.pop();
    if (stack.length >= LIST_MAX) stack.length = LIST_MAX - 1;
    (stack.length ? stack[stack.length - 1].kids : root).push(it);
    stack.push(it);
  }

  // Вид списка задаёт первый пункт уровня: `-` и `1.` вперемешку на одном уровне claude
  // не пишет, а гадать по каждому пункту значило бы рвать список ровно там, где раньше.
  const draw = (nodes) => {
    const tag = nodes[0].ordered ? 'ol' : 'ul';
    const li = nodes.map(n => `<li>${joinLines(n.lines)}` +
                              `${n.kids.length ? draw(n.kids) : ''}</li>`).join('');
    return `<${tag}>${li}</${tag}>`;
  };
  return draw(root);
}

// Строки пункта — через перенос, кроме стыка с блоком (код, таблица): блок и так
// начинается с новой строки, и `<br>` рядом с ним рисовал пустую строку над ним или
// под ним.
const BLOCK_LINE = /^\uE000\d+\uE000$/;
function joinLines(lines) {
  return lines.map((l, i) => (i && !BLOCK_LINE.test(l) && !BLOCK_LINE.test(lines[i - 1])
    ? '<br>' : '') + inline(l)).join('');
}

function inline(t) {
  return linkify(t
    .replace(/`([^`\n]+)`/g, '<code>$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    .replace(/(^|[\s(])\*([^*\n]+)\*/g, '$1<i>$2</i>')
    .replace(/\[([^\]\n]+)\]\((https?:\/\/[^)\s]+)\)/g,
             '<a href="$2" target="_blank" rel="noopener">$1</a>'));
}

// Голый url в тексте тоже ссылка: claude пишет их чаще, чем `[текст](url)`.
// Идёт последним и только после пробела, скобки или начала строки — url внутри уже
// готового `href="..."` или между `>` и `</a>` под это не подпадает и не заворачивается
// повторно. Хвостовая пунктуация в ссылку не входит: точка в конце предложения — точка.
// Вызывается и на тексте без разметки (промпт человека, строка инструмента), поэтому
// принимает уже экранированную строку и ничего больше с ней не делает.
function linkify(t) {
  return t.replace(/(^|[\s(])(https?:\/\/[^\s<]*[^\s<.,;:!?)\]'"])/g,
                   '$1<a href="$2" target="_blank" rel="noopener">$2</a>');
}

// --- md:end ---

function renderItem(it) {
  // Подставленный контекст: факт и объём, без содержимого.
  if (it.role === 'note') {
    return `<div class="msg note">↳ ${esc(it.text)}</div>`;
  }
  // Шаг — одна строка лога (с 2026-10-16, пачек больше нет): значок, описание и
  // длительность. Клик раскрывает под строкой IN и OUT (или DIFF у правок).
  // Описание — `desc`: у Bash его пишет сам claude, у правок это путь. Без него строкой
  // идёт сам аргумент, моноширинным — это команда, а не текст.
  // IN не рисуем, если он повторил бы строку: у Edit и Write аргумент и есть путь.
  // Длительность — «…», пока не пришёл результат: `pour` впишет её по `data-tid`,
  // вычтя `data-ts` вызова из времени ответа. Сами часы не показываем.
  if (it.role === 'tool') {
    const tid = it.id ? ` data-tid="${esc(it.id)}"` : '';
    const ts = it.ts ? ` data-ts="${it.ts}"` : '';
    const arg = it.full || it.text;
    const label = it.desc ? `<span>${esc(it.desc)}</span>` : `<code>${esc(it.text)}</code>`;
    const inBox = it.desc && it.desc === arg ? ''
      : `<div class=io><i>IN</i><pre>${linkify(esc(arg))}</pre></div>`;
    return `<details class="tool step"${tid}${ts}><summary title="${esc(it.name)}">` +
           `<b>${esc(it.icon)}</b>${label}<u>\u2026</u></summary>` +
           `${inBox}<div class="io out" hidden><i>OUT</i><pre></pre></div></details>`;
  }
  // Промпт человека остаётся текстом: он набирал его руками, и случайная звёздочка не
  // должна оказаться курсивом. Разметку рисуем только у ответа.
  if (it.role === 'user') {
    const ts = it.ts ? ` data-ts="${it.ts}"` : '';
    return `<div class="msg user"${ts}><div class=txt>${linkify(esc(it.text))}</div></div>`;
  }
  // Подписей «ты» и «claude» нет с 2026-10-16, полосы слева у ответа тоже: промпт
  // обведён контуром в цвет окна, всё вне контура — ответ.
  const ts = it.ts ? ` data-ts="${it.ts}"` : '';
  return `<div class="msg assistant"${ts}>` +
         `<div class=body>${md(it.text)}</div></div>`;
}

// Стрелка «есть ещё» только у окошка, где текст действительно не влез. Мерить можно
// лишь размеченное: окошки свёрнутого шага не отрисованы, и высота у них нулевая.
// Поэтому меряем в раскрытых шагах после каждой вставки и в шаге — в момент раскрытия.
// Промпты (`.user` с `.txt`) размечены всегда, их меряем при каждом вызове по логу.
function markMore(root) {
  const scope = root.matches?.('details.step, .user') ? root : null;
  const list = scope ? (scope.matches('.user') ? [scope] : scope.querySelectorAll('.io:not([hidden])'))
                     : root.querySelectorAll('details.step[open] .io:not([hidden]), .user:has(> .txt)');
  for (const io of list) {
    if (io.classList.contains('open')) continue;
    const el = io.lastElementChild;
    if (el && el.clientHeight) io.classList.toggle('more', el.scrollHeight > el.clientHeight + 1);
  }
}

// --- diff:begin ---
// Diff правки у Edit и Write. Куски приходят готовым unified diff с номерами строк из
// файла (`_diff` в transcript.py), здесь их только раскладываем.
//
// Две колонки: слева было, справа стало. Подряд идущие `-` и следующие за ними `+`
// встают друг напротив друга — это и есть «строку заменили». Лишние остаются с пустой
// клеткой напротив, контекст стоит в обеих колонках. Строка `\` — «No newline at end of
// file» от diff, строкой файла она не является и не рисуется.
function diffRows(hunks) {
  const rows = [];
  for (const h of hunks) {
    let o = h.o, n = h.n, del = [], add = [];
    const flush = () => {
      for (let i = 0; i < Math.max(del.length, add.length); i++)
        rows.push([del[i] || null, add[i] || null]);
      del = []; add = [];
    };
    if (rows.length) rows.push('gap');
    for (const line of h.lines) {
      const c = line[0], t = line.slice(1);
      if (c === '-') { if (add.length) flush(); del.push([o++, t, 'del']); }
      else if (c === '+') add.push([n++, t, 'add']);
      else if (c === ' ') { flush(); rows.push([[o++, t, ''], [n++, t, '']]); }
    }
    flush();
  }
  return rows;
}

const diffCell = (x) => x
  ? `<td class=ln>${x[0]}</td><td class="${x[2]}">${esc(x[1])}</td>`
  : '<td class=ln></td><td class=none></td>';

// Одна колонка — у нового файла (левая половина была бы пустой на всю высоту) и на узком
// экране: две колонки кода по 180px на телефоне не читаются. Тогда строки идут подряд,
// как в `git diff`: удалённые над добавленными.
function diffHTML(d, narrow) {
  const rows = diffRows(d.hunks);
  const gap = (span) => `<tr class=gap><td colspan=${span}>\u22ef</td></tr>`;
  let body;
  if (d.new) {
    body = rows.map(r => r === 'gap' ? gap(2) : `<tr>${diffCell(r[1])}</tr>`).join('');
  } else if (narrow) {
    body = rows.map(r => r === 'gap' ? gap(2)
      : r[0] && r[1] && !r[0][2] ? `<tr>${diffCell(r[1])}</tr>`        // контекст — один раз
      : (r[0] ? `<tr>${diffCell(r[0])}</tr>` : '') + (r[1] ? `<tr>${diffCell(r[1])}</tr>` : '')
    ).join('');
  } else {
    body = rows.map(r => r === 'gap' ? gap(4) : `<tr>${diffCell(r[0])}${diffCell(r[1])}</tr>`)
      .join('');
  }
  const more = d.more > 0 ? `<div class=more>\u2026 ещё ${d.more} строк</div>` : '';
  const cls = d.new || narrow ? 'dv one' : 'dv';
  return `<div class="${cls}"><table>${body}</table>${more}</div>`;
}
// --- diff:end ---

// --- tools:begin ---
// Сколько сообщений держим в логе панели. Транскрипт длинной сессии даёт их больше
// тысячи, и каждое — живой узел со своей раскладкой: панель тормозит тем сильнее, чем
// дольше сессия. История при этом никуда не девается, она в файле сессии; на экране
// нужен хвост, и перечитывают его прокруткой, а не поиском по годовой ленте.
// Тысяча, а не триста, с 2026-10-16: шаги инструментов больше не сворачиваются в
// пачку, и каждый теперь отдельный элемент лога — прогон в полсотни шагов занимал бы
// шестую часть потолка.
const LOG_MAX = 1000;

// Лишнее — с головы лога.
// Убранное сверху сдвигает всё, что ниже, вверх на свою высоту. Chrome держит видимый
// текст на месте сам (scroll anchoring), Safari этого не умеет — и у читающего историю
// текст уезжал из-под глаз. Там, где браузер не якорит сам, возвращаем позицию руками;
// где якорит — не трогаем, иначе сдвиг вычтется дважды.
const ANCHORS = CSS.supports('overflow-anchor', 'auto');
function trim(box) {
  if (box.children.length <= LOG_MAX) return;
  const before = box.scrollHeight;
  while (box.children.length > LOG_MAX) box.firstElementChild.remove();
  if (!ANCHORS) box.scrollTop -= before - box.scrollHeight;
}

// Длительность шага подписью: секунды до минуты, дальше — минуты и секунды.
const took = (ms) => ms < 1000 ? '<1 с' : ms < 60000 ? Math.round(ms / 1000) + ' с' : fmt(ms / 1000);

function pour(box, items) {
  for (const it of items) {
    // Результат вписывается в свой шаг, а не встаёт в лог отдельной строкой. Шага нет —
    // его срезал `LOG_MAX` или он был до начала потока, — тогда и вписывать некуда.
    if (it.role === 'out') {
      const step = it.id && box.querySelector(`.step[data-tid="${CSS.escape(it.id)}"]`);
      if (!step) continue;
      const o = step.querySelector('.out');
      // Пустой успех приходит ради времени ответа: окошко ему не нужно.
      o.hidden = !(it.text || it.diff || it.err);
      o.classList.toggle('err', !!it.err);
      step.classList.toggle('bad', !!it.err);
      const at = Number(step.dataset.ts);
      if (it.ts && at) step.querySelector('summary u').textContent = took(it.ts - at);
      // У правки вместо «updated successfully» — diff. Подпись своя: это уже не
      // вывод команды, а то, что стало с файлом.
      if (it.diff) {
        o.classList.add('diff');
        o.innerHTML = '<i>DIFF</i>' + diffHTML(it.diff, NARROW.matches);
      } else {
        // `pre` по имени, а не последним потомком: окошко не должно зависеть от того,
        // во что его успел завернуть кто-то ещё.
        o.querySelector('pre').textContent = it.text;
      }
      continue;
    }
    box.insertAdjacentHTML('beforeend', renderItem(it));
  }
}
// --- tools:end ---

// Строка итога под каждым прошлым ходом: сколько шёл, во сколько кончился, и значок
// «поделиться». У последнего хода её рисует событие `stat` потока, у прошлых — новый
// промпт: он и есть знак, что ход кончился. Время — из меток транскрипта, хранить
// ничего не нужно. Ход, где строка от `stat` уже стоит, не трогаем.
function markTurns(box) {
  for (const u of box.querySelectorAll('.msg.user[data-ts]:not([data-turn])')) {
    u.dataset.turn = '1';
    let el = u.previousElementSibling, last = null, answered = false;
    while (el && !el.matches('.msg.user, .stat')) {
      answered ||= el.matches('.msg.assistant');
      if (!last && el.matches('.msg.assistant[data-ts]')) last = el;
      el = el.previousElementSibling;
    }
    if (!answered || el?.matches('.stat')) continue;
    // Начало хода срезал `LOG_MAX` — тогда остаётся только значок.
    const start = Number(el?.dataset.ts), end = Number(last?.dataset.ts);
    u.insertAdjacentHTML('beforebegin',
      start && end ? turnRow((end - start) / 1000, end) : turnRow());
  }
}

// Без аргументов — строка из одного значка, для прошлых ходов.
function turnRow(secs, endMs) {
  const tip = navigator.share ? 'поделиться ответом' : 'скопировать ответ';
  const when = endMs ? `✓ ${fmt(secs)} · ${new Date(endMs).toTimeString().slice(0, 5)} ` : '';
  return `<div class="msg note stat">${when}` +
         `<button class=share type=button title="${tip}">${SHARE_ICON}</button></div>`;
}
// Одним обработчиком на всю страницу: строки рисуются строкой HTML в трёх местах.
document.addEventListener('click', (e) => {
  const btn = e.target.closest('.stat .share');
  if (btn) shareAbove(btn.closest('.stat'), btn);
});

// Поток на панель: один EventSource — один транскрипт, и сервер помнит по нему свой
// оффсет сам. Открывается вместе с панелью, закрывается вместе с ней; переоткрывать
// приходится только когда панель меняет сессию, потому что адрес потока задан при
// создании и поменять его на лету EventSource не даёт.
const streams = new Map();

function watch(p) {
  unwatch(p);
  if (!p.session || dead) return;
  // Поток с начала перерисует лог целиком — итог под ним надо нарисовать заново. При
  // переподключении с места строка уже стоит, и второй раз её рисовать не надо.
  if (!p.next) shownStats.delete(p.pane);
  const q = new URLSearchParams({ project: p.project, id: p.session, from: p.next });
  const es = new EventSource('api/stream?' + q);
  es.onmessage = (e) => absorb(p, JSON.parse(e.data));
  // Итог последнего прогона сессии: сколько шёл и во сколько кончился. Сервер держит его
  // в базе и шлёт, когда транскрипт дочитан, — поэтому после F5 строка встаёт на место.
  es.addEventListener('stat', (e) => {
    const stat = JSON.parse(e.data);
    showOnce(shownStats, p, stat, stat?.at, () => {
      log(p, turnRow(stat.secs, stat.at * 1000));
    });
  });
  // Переподключение после обрыва браузер делает сам. Но у вкладки с истёкшей сессией
  // SSO обрыв вечный: каждая попытка уходит редиректом на вход. Останавливает её тот же
  // счётчик отказов, что и опрос статуса — он ставит `dead`, а мы закрываем поток.
  // Случай «сервер ответил не 200» сюда не относится: его EventSource считает фатальным
  // и не повторяет вовсе, поднимает такой поток сторож в tick().
  es.onerror = () => { if (dead) unwatch(p); };
  streams.set(p.pane, es);
}

function unwatch(p) {
  streams.get(p.pane)?.close();
  streams.delete(p.pane);
}

function absorb(p, data) {
  const first = p.next === 0 || data.reset;
  p.next = data.next; save();
  // Транскрипт переписали, и сервер читает его заново: показанное относится к прежнему
  // содержимому. Стираем лог, иначе история встанет в панель дважды.
  if (data.reset) {
    const box = document.querySelector('#pane-' + p.pane + ' .log');
    if (box) box.innerHTML = '';
  }
  setCtx(p, data.ctx);
  if (!data.items.length) return;
  const box = document.querySelector('#pane-' + p.pane + ' .log');
  if (!box) return;
  const wasEnd = atEnd(box);
  // Свой промпт приехал из транскрипта — снимаем локальную копию и строку «в очереди»
  // вместе с ней. Место в логе задаёт транскрипт: локальная копия стоит в порядке
  // отправки, а он совпадает с настоящим только пока промпты идут по одному.
  // Совпадение снимаем по одному на отправку: тот же текст мог быть отправлен и раньше,
  // в истории он законный.
  const queue = echoes.get(p.pane) || [];
  for (const e of dropEcho(data.items, queue)) e.nodes.forEach(n => n?.remove());
  if (!queue.length) echoes.delete(p.pane);
  pour(box, data.items);
  markTurns(box);
  trim(box);
  wireCopy(box);
  markMore(box);
  if (wasEnd || first) box.scrollTop = 1e9;
  // Вставка прокрутки не вызывает, поэтому кнопку двигаем руками: лог вырос, и низ
  // уехал даже у того, кто не трогал колесо.
  const down = document.querySelector('#pane-' + p.pane + ' .down');
  if (down) down.hidden = atEnd(box);
  // Полоска «чей ход» живёт прокруткой, а вставка её не вызывает: лог вырос, и промпт
  // над верхним краем мог смениться, пока строка показывает прежний.
  const pin = document.querySelector('#pane-' + p.pane + ' .pin');
  if (pin) showPin(box, pin);
}

// Сравниваем с последними ответами, а не со всей панелью: тот же текст мог быть в
// истории давно и законно.
function lastAnswerHas(p, text) {
  const msgs = document.querySelectorAll('#pane-' + p.pane + ' .msg.assistant');
  const needle = text.trim().toLowerCase();
  return [...msgs].slice(-3).some(m => m.textContent.toLowerCase().includes(needle));
}

const fmt = (sec) => {
  const s = Math.max(0, Math.round(sec));
  return s < 3600 ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`
                  : `${Math.floor(s / 3600)}ч ${Math.floor(s % 3600 / 60)}м`;
};

// Сколько шёл запуск на прошлом тике: в момент, когда панель освободилась, сервер уже
// не знает длительности, а в уведомлении она — самое интересное.
const lastElapsed = new Map();

// Уведомление шлём только когда вкладки не видно: на экране пульсирующая рамка и так
// заметна, а дубль поверх неё раздражает. tag сворачивает повторы по одной панели.
function notifyDone(p, seconds) {
  if (!canNotify()) return;
  if (!document.hidden) return;
  const where = SOLO ? '' : ' · ' + p.project.split('/').pop();
  new Notification(`claude${where}`,
    { body: seconds ? `ответ готов за ${fmt(seconds)}` : 'ответ готов', tag: p.pane });
}

let ticks = 0;

// Одна панель за тик. Возвращает, занята ли она: `tick` считает таких для заголовка
// вкладки. Порядок шагов внутри не случаен — см. комментарий у подсказки.
function tickPane(p, st) {
  const scope = 'web:' + p.pane;
  const queued = (st.queued || {})[scope] || [];
  const err = (st.errors || {})[scope];
  let el = document.getElementById('pane-' + p.pane);
  // Окно без заголовка — пустая секция: от неё остаются две рамки, на телефоне это
  // полоска в несколько пикселей поперёк экрана. Как она получается, поймать не
  // удалось (2026-09-26), поэтому чиним по факту: секция без шапки перерисовывается
  // из той же записи в `panes`, где лежит всё нужное — проект, сессия, оффсет.
  if (el && !el.querySelector('header')) {
    el.remove();
    drawPane(p);
    el = document.getElementById('pane-' + p.pane);
  }
  // Свой запуск — либо начатый этой панелью, либо любой другой над той же сессией:
  // из топика Telegram или из соседней панели. Скоупы у них разные, транскрипт один,
  // и без сопоставления по сессии панель молчала, пока в неё сыпались ответы.
  const mine = (st.runs || []).find(
    (r) => r.scope === scope || (p.session && r.session === p.session));
  const busy = !!mine;

  // Промпт вставал в очередь без сессии, claude придумал её уже в этом прогоне.
  // Ответ на отправку её не содержал, зато содержит статус — отсюда и берём.
  if (!p.session && mine && mine.scope === scope && mine.session) {
    p.session = mine.session;
    p.next = 0;
    save();
    watch(p);
    setWho(p);
    loadTree().catch(() => {});
  }

  // Сторож потока. EventSource переподключается сам только после разрыва живого
  // соединения; ответ не 200 — например 502 от Traefik, пока бот перезапускается —
  // он по спецификации считает фатальным и закрывается навсегда. Панель при этом
  // молчит, а баннер «офлайн» не появляется: /api/status отвечает как ни в чём не
  // бывало. Тик и так ходит раз в три секунды, поэтому проверка стоит сравнения.
  const es = streams.get(p.pane);
  if (p.session && !dead && (!es || es.readyState === EventSource.CLOSED)) watch(p);

  el?.classList.toggle('busy', busy);
  // Передача ждёт конца прогона `/handoff`. Начала прогона тик может не застать, если
  // он упал сразу, — тогда через минуту всё равно идём проверять файл.
  if (p.handoff) {
    if (busy) p.handoff.seen = true;
    else if (!queued.length && (p.handoff.seen || Date.now() / 1000 - p.handoff.since > 60)) finishHandoff(p);
  }
  // Прогон кончился — «стоп» снова живая. Снимаем здесь, а не по ответу на отмену:
  // сервер отвечает раньше, чем процесс успевает умереть, и кнопка вернулась бы в
  // рабочий вид при всё ещё мигающем окне.
  if (el && !busy) {
    el.classList.remove('stopping');
    const btn = el.querySelector('.stop');
    if (btn) btn.disabled = false;
  }
  // Следующий промпт предсказывает CLI, и приезжает он со статусом: бот держит его
  // по сессии в базе, поэтому подсказка переживает и F5, и рестарт бота, и видна во
  // второй вкладке с той же сессией. Снимает её сам бот, когда в сессию уходит новый
  // промпт.
  //
  // Ставим на каждом тике, а не на переходе «занята → свободна»: после перезагрузки
  // перехода не случится, а подсказка уже есть. В непустое поле не лезем — placeholder
  // там и так не виден, а `hints` читает Tab.
  //
  // Стоит ПОСЛЕ переключения `busy` и разблокировки «стоп» намеренно. Всё, что в этом
  // цикле стоит до них, при исключении оставляет окно навсегда занятым, с нажатой
  // кнопкой и без единой строки в консоли. Подсказка такой цены не стоит.
  //
  // Ищем по сессии, а не по скоупу: скоуп — это id окна, новый на каждое открытие, и
  // переоткрытая из списка сессия своей подсказки не находила.
  const tip = busy || !p.session ? null : ((st.suggest || {})[p.session] || null);
  hints.set(p.pane, tip);
  const box = el?.querySelector('textarea');
  if (box && !box.value) box.placeholder = tip || BLANK;

  const timer = el?.querySelector('.timer');
  if (timer) {
    const foreign = busy && mine.scope !== scope;
    // «+2» рядом с таймером: сколько промптов ждут своей очереди в этой панели.
    // Сами они видны полосками внизу лога, и то и другое — из одного списка.
    timer.textContent = (busy ? (foreign ? '↗ ' : '') + fmt(mine.secs) : '')
                      + (queued.length ? ` +${queued.length}` : '');
    timer.title = foreign ? 'запуск начат не из этой панели' : '';
  }

  // Застрявшее эхо: панель свободна, очередь пуста — значит всё, что могло приехать
  // из транскрипта, приехало, и оставшиеся записи уже не встретятся никогда.
  sweepEchoes(p.pane, !busy && !queued.length, Date.now());
  drawQueue(p, queued);

  // Переход «занята → свободна» — единственный момент, когда есть что сообщить.
  if (busy) {
    lastElapsed.set(p.pane, mine.secs);
  } else if (lastElapsed.has(p.pane)) {
    notifyDone(p, lastElapsed.get(p.pane));
    lastElapsed.delete(p.pane);
    // Метим окно и держим метку до клика. Не метим единственный случай — окно впереди
    // и вкладка на экране: там ответ видно своими глазами. Раньше условие было только
    // про «впереди», и прогон, закончившийся в свёрнутой вкладке, следа не оставлял:
    // человек возвращался к панели, где всё выглядит как до запуска.
    // Точка в списке слева на этот случай не встаёт — она только для сессий без окна,
    // а системное уведомление уходит лишь при свёрнутой вкладке.
    const watched = el && el.classList.contains('act') && !document.hidden;
    if (el && !watched) {
      el.classList.add('ready');
      // Упал прогон или дошёл до конца — знак разный. Ошибку сервер держит по скоупу
      // до следующего запуска, поэтому она ещё здесь в тот же тик.
      el.classList.toggle('bad', !!err);
    }
  }

  // Упавший прогон: показываем текст один раз, до следующего запуска в этой панели.
  // Причину claude часто пишет и в сам ответ — например про исчерпанный лимит. Тогда
  // красная строка была бы вторым экземпляром того же текста.
  showOnce(shownErr, p, err, err, () => {
    if (!lastAnswerHas(p, err)) log(p, `<div class="msg err">❌ ${esc(err)}</div>`);
  });

  // Ответ местной команды (`/cost`, `/model`, `/context`): claude отвечает на них сам
  // и в транскрипт ответ не пишет, поэтому поток его не принесёт — только статус.
  // Рисуем обычным ответом claude, потому что это он и есть.
  const said = (st.local || {})[scope];
  showOnce(shownLocal, p, said, said, () => {
    log(p, renderItem({ role: 'assistant', text: said }));
    wireCopy(document.querySelector('#pane-' + p.pane + ' .log'));
  });

  return busy;
}

async function tick() {
  if (dead) return;
  // Неудачный опрос пропускаем целиком, а не рисуем по пустому статусу. Пустой статус
  // значил «итога нет»: `showOnce` забывал показанное, и следующий удачный тик рисовал
  // строку итога заново. Телефон со свёрнутым Safari копил так по строке на каждый
  // провал. Заодно не гасли панели, которые на деле работают.
  let st;
  try { st = await get('api/status'); } catch (e) { return; }
  // Модель бота сменили командой `/model` — панели без своего выбора идут за ней.
  if (st.model && st.model.id !== botModel?.id) {
    botModel = st.model;
    refillModels();
  }
  // Только по живому ответу: у запасного `st` выше поля `limits` нет вовсе, и один
  // неудачный опрос — рестарт бота, моргнувший Traefik — гасил полоски до следующего
  // тика. Выглядело как «панель лимитов периодически прячется».
  if ('limits' in st) setPlan(st.limits, st.auth);
  trackRuns(st.runs || []);
  let running = 0;
  for (const p of panes) if (tickPane(p, st)) running++;
  markList();
  // Число работающих панелей в заголовке вкладки: видно, даже когда браузер свёрнут.
  // Дописываем к TITLE, а не к слову «claude»: имя инстанса ставит сервер, и tick,
  // затирающий заголовок раз в три секунды, стирал его через секунды после загрузки.
  document.title = running ? `● ${running} · ${TITLE}` : TITLE;

  // Сессию могли начать в Telegram или в соседней панели — список слева должен это
  // увидеть сам, а не после перезагрузки страницы.
  // Каждый пятый тик перечитываем и проекты: папка, заведённая в дереве файлов,
  // становится проектом сама, без F5.
  if (++ticks % 5 === 0 && !$('find').value.trim()) loadTree().catch(() => {});
}

// Сайдбар: состояние переживает перезагрузку, но записывается только по клику. Первый
// заход решается шириной экрана — на телефоне 280 пикселей из 390 забирал список сессий,
// и на панель оставалось меньше трети. Записывай мы и этот выбор, один заход с телефона
// оставил бы сайдбар скрытым и на большом экране.
// --- fold:begin ---
// Сравнение со строкой, а не проверка на истинность: сохранённый '0' истинен сам по
// себе, и «показать» превратилось бы в «спрятать» на первой же перезагрузке.
const foldedAtStart = (saved, narrow) => saved === null ? narrow : saved === '1';
// --- fold:end ---
document.body.classList.toggle('folded',
  foldedAtStart(localStorage.getItem('folded'), NARROW.matches));
$('fold').onclick = () => {
  const on = !document.body.classList.contains('folded');
  document.body.classList.toggle('folded', on);
  localStorage.setItem('folded', on ? '1' : '0');
};

// Терминал. iframe создаётся при первом открытии и дальше только прячется: скрытый
// держит и websocket, и экран tmux, а новый начинал бы с пустого места. Сессия tmux
// одна и с постоянным именем, поэтому F5 возвращает тот же экран.
const term = $('term');
const showTerm = (on) => {
  document.body.classList.toggle('term', on);
  localStorage.setItem('term', on ? '1' : '0');
  // Кадр создаём один раз и держим: пересоздание рвало бы websocket и мигало экраном.
  // `prepend`, а не `innerHTML`, — кнопка копирования живёт в этом же блоке.
  if (on && drawer() === 'term' && !term.querySelector('iframe')) {
    const frame = document.createElement('iframe');
    frame.src = 'term/';
    frame.title = 'терминал';
    $('drawtabs').after(frame);
  }
  brSync();
};
// Вставка в терминал с телефона. xterm.js рисует экран на canvas, а принимает ввод
// невидимым полем в точку — долгому нажатию не за что зацепить меню «Вставить». Буфер
// читаем сами и отдаём в `term.paste` — его ttyd выставляет в `window.term`, а iframe
// с того же домена. `paste`, а не посимвольно: он заворачивает текст в bracketed paste,
// и многострочное встаёт в строку bash целиком, не выполняясь до Enter.
// Буфер не отдали (отказ, старый браузер) — системное окно ввода: в нём долгое нажатие
// и «Вставить» работают как в любом поле.
$('tpaste').onclick = async () => {
  const t = term.querySelector('iframe')?.contentWindow?.term;
  if (!t) return;
  let text = '';
  try { text = await navigator.clipboard.readText(); } catch {}
  if (!text) text = prompt('текст для терминала') || '';
  if (text) { t.paste(text); t.focus(); }
};
// Что сейчас в шторке. Браузер без своей вкладки недоступен — тогда терминал.
const drawer = () => {
  const d = localStorage.getItem('drawer');
  return d === 'cron' || d === 'board' || (d === 'browser' && !$('dt-br').hidden) ? d : 'term';
};
term.style.setProperty('--th', (localStorage.getItem('termh') || Math.round(innerHeight * 0.4)) + 'px');

// Полоска и переключает, и тянет — разводим по расстоянию: сдвиг до четырёх пикселей
// считаем кликом, дальше начинается высота. Порог нужен пальцу, мышь и так точна.
$('termbar').onpointerdown = (e) => {
  if (e.button) return;
  e.preventDefault();
  const bar = $('termbar');
  bar.setPointerCapture(e.pointerId);
  const y0 = e.clientY, h0 = term.getBoundingClientRect().height || innerHeight * 0.4;
  let dragged = false;
  bar.onpointermove = (ev) => {
    if (!dragged && Math.abs(ev.clientY - y0) < 4) return;
    dragged = true;
    if (!document.body.classList.contains('term')) showTerm(true);
    // Пределы: ниже 60px от терминала нет толку, выше окна минус 80px исчезают панели.
    const h = Math.min(innerHeight - 80, Math.max(60, h0 + (y0 - ev.clientY)));
    term.style.setProperty('--th', h + 'px');
    localStorage.setItem('termh', Math.round(h));
  };
  bar.onpointerup = bar.onpointercancel = () => {
    bar.onpointermove = null;
    if (!dragged) showTerm(!document.body.classList.contains('term'));
  };
};

// Общий браузер во второй вкладке шторки: картинка вкладки Chromium и ввод в неё, через
// `/api/browser/ws` (src/browser.py). Соединение живёт, только пока вкладка «браузер»
// видна: закрыли шторку, переключились на терминал или ушли со страницы — сокет
// закрывается, сервер рвёт CDP-сессию, и кадры перестают идти.
// Ввод: клики и колесо — по canvas, текст — через невидимое поле #brinput. Поле нужно
// телефону: экранная клавиатура поднимается только для поля в фокусе, а canvas им не
// является. Печатные символы идут событием input (так работают и IME, и вставка), а
// keydown пересылает только клавиши без символа — иначе буква печаталась бы дважды.
const brc = $('brcanvas'), brin = $('brinput'), brurl = $('brurl'), brsel = $('brtabs');
let bws = null, bdev = {w: 1, h: 1}, brTimer = 0;
// Где на canvas нарисован кадр, в css-пикселях: кадр вписан с сохранением пропорций, и
// клики пересчитываются по этой рамке, а не по всему canvas.
let brRect = {x: 0, y: 0, w: 1, h: 1};
const brCoarse = matchMedia('(pointer: coarse)');
let bimg = new Image();
// Кадры приходят быстрее, чем грузятся картинки. Одна общая картинка с переназначаемым
// onload теряла подтверждение кадра, который перебил следующий, — а без подтверждения
// Chromium перестаёт слать кадры, и картинка замерзала. Теперь у кадра своя картинка,
// подтверждается каждый, рисуется только самый свежий.
let brSeq = 0, brShown = 0;
// Прямоугольники полей ввода на странице, css-пиксели вкладки. Сервер присылает их сам
// после перерисовки (src/browser.py, EDITS), и в момент касания панель решает без
// запроса: ответ на запрос по мобильной сети приходил позже, чем отпускался палец, а
// клавиатуру iOS поднимает только внутри жеста.
let brEdits = [];
const brOnEdit = (p) => brEdits.some(([x, y, w, h]) => p.x >= x && p.x <= x + w && p.y >= y && p.y <= y + h);
const brSay = (t) => { $('brsay').textContent = t; };
const brOn = () => document.body.classList.contains('term') && drawer() === 'browser' && !document.hidden;
const brSend = (m) => { if (bws && bws.readyState === 1) bws.send(JSON.stringify(m)); };
const brMods = (e) => (e.altKey ? 1 : 0) | (e.ctrlKey ? 2 : 0) | (e.metaKey ? 4 : 0) | (e.shiftKey ? 8 : 0);
const brXY = (e) => {
  const r = brc.getBoundingClientRect();
  return {x: Math.round((e.clientX - r.left - brRect.x) / brRect.w * bdev.w),
          y: Math.round((e.clientY - r.top - brRect.y) / brRect.h * bdev.h)};
};
// Телефон просит мобильную вёрстку — иначе десктопная страница в 390px мелкая.
const brSize = () => brSend({t: 'size', w: Math.round(brc.clientWidth), h: Math.round(brc.clientHeight),
  mobile: brCoarse.matches});
// Почему закрылось соединение — в лог бота. Шторка пересоздавала его каждые 5-10 с, и
// по логам сервера и Traefik не было видно, кто его закрывает.
let brSince = 0;
const brLog = (why, extra = {}) => fetch('api/browser/log', {method: 'POST', keepalive: true,
  headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({why, alive_ms: brSince ? Date.now() - brSince : null, ...extra})}).catch(() => {});
const brClose = (why) => {
  const w = bws; bws = null;
  if (w) { brLog(why); w.onclose = null; w.close(); }
};
const brTabs = async () => {
  try { const r = await fetch('api/browser/tabs'); return r.ok ? await r.json() : null; } catch (e) { return null; }
};
// Последний кадр — в canvas, вписанным с сохранением пропорций. Зовётся и на кадр, и на
// смену размера шторки: иначе до следующего кадра браузер сам растягивал старую картинку
// canvas под новый размер, и её сплющивало.
const brDraw = () => {
  if (!bimg.naturalWidth) return;
  // Вписываем с сохранением пропорций. Растягивание на весь canvas искажало картинку
  // всё время, пока шторку тянут: новый размер страницы приезжает с задержкой.
  const dpr = devicePixelRatio || 1;
  const cw = brc.clientWidth, ch = brc.clientHeight;
  const w = Math.round(cw * dpr), h = Math.round(ch * dpr);
  if (brc.width !== w || brc.height !== h) { brc.width = w; brc.height = h; }
  // Пропорции — по самой картинке, а не по метаданным: первый кадр после смены размера
  // приходит с новыми метаданными и старой картинкой, и по ним он растягивался.
  const iw = bimg.naturalWidth || bdev.w, ih = bimg.naturalHeight || bdev.h;
  const k = Math.min(cw / iw, ch / ih);
  brRect = {x: (cw - iw * k) / 2, y: (ch - ih * k) / 2, w: iw * k, h: ih * k};
  const g = brc.getContext('2d');
  g.clearRect(0, 0, w, h);
  g.drawImage(bimg, brRect.x * dpr, brRect.y * dpr, brRect.w * dpr, brRect.h * dpr);
};
// brOpening — защита от повторного входа: пока ждём список вкладок, bws ещё пуст, и второй
// brSync открывал второе соединение. Первое оставалось сиротой и дёргало размер вкладки.
let brOpening = false;
const brOpen = async () => {
  if (bws || brOpening) return;
  brOpening = true;
  let tabs;
  try { tabs = await brTabs(); } finally { brOpening = false; }
  if (!brOn() || bws) return;
  if (!tabs || !tabs.length) { brSay(tabs ? 'в браузере нет вкладок' : 'браузер не отвечает'); return; }
  let tab = localStorage.getItem('brtab');
  if (!tabs.some((t) => t.id === tab)) tab = (tabs.find((t) => !t.url.startsWith('about:')) || tabs[0]).id;
  localStorage.setItem('brtab', tab);
  brsel.replaceChildren(...tabs.map((t) => new Option((t.title || t.url || 'вкладка').slice(0, 40), t.id, false, t.id === tab)));
  const cur = tabs.find((t) => t.id === tab);
  if (document.activeElement !== brurl) brurl.value = cur ? cur.url : '';
  brSay('подключаюсь…');
  const u = new URL('api/browser/ws?tab=' + tab, location.href);
  u.protocol = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const ws = bws = new WebSocket(u);
  ws.onopen = () => { brSince = Date.now(); brSay(''); brSize(); };
  ws.onmessage = (e) => {
    const m = JSON.parse(e.data);
    if (m.t === 'frame') {
      // Подтверждение — после загрузки: пока кадр не готов, следующий не нужен.
      const seq = ++brSeq, img = new Image();
      img.onload = img.onerror = () => {
        if (seq > brShown && img.naturalWidth) { brShown = seq; bimg = img; bdev = {w: m.w, h: m.h}; brDraw(); }
        if (m.n != null) brSend({t: 'ack', n: m.n});   // первый кадр-скриншот не подтверждают
      };
      img.src = 'data:image/jpeg;base64,' + m.data;
    } else if (m.t === 'edits') {
      brEdits = m.r;
    } else if (m.t === 'url') {
      if (document.activeElement !== brurl) brurl.value = m.url;
    } else if (m.t === 'gone') {
      brSay(m.why || 'вкладка недоступна');
      localStorage.removeItem('brtab');
    }
  };
  ws.onclose = (e) => {
    if (bws !== ws) return;
    brLog('сокет закрыт не панелью', {code: e.code, reason: e.reason, clean: e.wasClean});
    bws = null;
    if (brOn()) { brSay('связь потеряна, переподключаюсь…'); setTimeout(brSync, 2000); }
  };
};
// Расписание: `/data/schedule.json` бота, его задачи и их запуски. Правит файл редактор
// панели или claude, вкладка только смотрит, запускает и выключает. Опрос раз в 5 с и
// только пока вкладка на экране.
let cronTimer = 0, cronFile = '/data/schedule.json', cronExists = false;
const CRON_HINT = `Задача — объект в списке:
[{"name": "digest", "cron": "0 9 * * 1-5", "prompt": "/porto-digest",
  "tools": ["Skill", "Bash"], "enabled": true}]
cron — минута час день месяц день_недели, по времени сервера.
Необязательные поля: project, model, effort, tools ([] — без инструментов), enabled.`;
const cronWhen = (sec) => {
  if (!sec) return '—';
  const d = new Date(sec * 1000);
  const hm = d.toTimeString().slice(0, 5);
  return d.toDateString() === new Date().toDateString() ? hm
    : d.toLocaleDateString('ru', {day: 'numeric', month: 'short'}) + ' ' + hm;
};
const cronRow = (j) => {
  const l = j.last;
  const st = j.running ? 'идёт' : !l ? '' : !l.end ? 'оборван' : l.error ? '✗ ' + l.error : '✓';
  const link = l && l.session ? ` <button class=csess data-project="${esc(l.project)}"
    data-id="${esc(l.session)}">сессия</button>` : '';
  const next = j.error ? `<span class=cbad>${esc(j.error)}</span>` : j.enabled ? cronWhen(j.next) : 'выкл';
  return `<tr class="${j.enabled ? '' : 'off'}" data-name="${esc(j.name)}">
    <td><button class=ctog title="${j.enabled ? 'выключить' : 'включить'}">⏻</button></td>
    <td title="${esc(j.prompt)}">${esc(j.name)}</td><td><code>${esc(j.cron)}</code></td>
    <td>${next}</td>
    <td class=clast title="${esc(st)}">${l ? cronWhen(l.at) : '—'} ${esc(st)}${link}</td>
    <td><button class=crun title="запустить сейчас"${j.error ? ' disabled' : ''}>▶</button></td></tr>`;
};
async function cronLoad() {
  let d;
  try {
    const r = await fetch('api/cron');
    if (!r.ok) throw new Error('ответ ' + r.status);
    d = await r.json();
  } catch (e) { $('csay').textContent = 'расписание не получить: ' + e.message; return; }
  cronFile = d.path; cronExists = d.exists;
  $('csay').textContent = d.path;
  $('cerr').hidden = !d.error;
  $('cerr').textContent = d.error ? d.error + ' — работает прошлая исправная версия' : '';
  $('ctable').innerHTML = d.jobs.length ? '<tr><th></th><th>задача</th><th>cron</th>'
    + '<th>следующий</th><th>последний</th><th></th></tr>' + d.jobs.map(cronRow).join('') : '';
  $('chint').hidden = d.jobs.length > 0;
  $('chint').textContent = (d.exists ? 'Задач нет. ' : 'Файла нет, «править» создаст его. ') + CRON_HINT;
}
function cronSync() {
  clearInterval(cronTimer); cronTimer = 0;
  if (!document.body.classList.contains('term') || drawer() !== 'cron' || document.hidden) return;
  cronLoad();
  cronTimer = setInterval(cronLoad, 5000);
}
$('ctable').onclick = async (e) => {
  const b = e.target.closest('button');
  if (!b) return;
  const name = b.closest('tr').dataset.name;
  if (b.classList.contains('csess')) {
    addPane({pane: uid(), project: b.dataset.project, session: b.dataset.id, next: 0, title: name});
    return;
  }
  b.disabled = true;
  const url = b.classList.contains('crun') ? 'api/cron/run' : 'api/cron/toggle';
  if (await ask(url, {name}, 'не вышло')) cronLoad();
  else b.disabled = false;
};
$('cedit').onclick = async () => {
  if (!cronExists) {
    const i = cronFile.lastIndexOf('/');
    if (!await ask('api/new', {dir: cronFile.slice(0, i), name: cronFile.slice(i + 1)}, 'не создать')) return;
    cronExists = true;
  }
  addPane({pane: uid(), file: cronFile});
};
$('creload').onclick = cronLoad;

// Доска: карточки задач песочницы (`board.py`). Человеку можно всё: пропустить, снять,
// продолжить, передать. Строка раскрывается кликом — текст и история. Опрос раз в 5 с,
// пока вкладка на экране.
let bdTimer = 0, bdCards = [], bdNames = [];
const bdOpen = new Set();
const BD_ACTS = {approve: 'пропустить', back: 'продолжить', done: 'сделано', drop: 'снять',
  give: 'передать', note: 'заметка'};
const bdShut = (c) => c.stage === 'done' || c.stage === 'drop';
const bdActs = (c) => bdShut(c) ? ['note']
  : [...(c.stage === 'new' ? ['approve'] : c.stage === 'wait' ? ['back', 'done'] : ['done']), 'drop', 'give', 'note'];
const bdShow = (c, f) => f === 'all' || (f === 'me'
  ? c.stage === 'new' || c.wait === 'я' || (c.owner === 'я' && !bdShut(c)) : !bdShut(c));
const bdLink = (v) => /^https?:\/\//.test(v) ? `<a href="${esc(v)}" target=_blank rel=noopener>${esc(v)}</a>` : esc(v);
const bdRow = (c) => {
  const wait = c.stage === 'wait' ? ' → ' + (c.wait || 'условие') : '';
  const more = !bdOpen.has(c.id) ? '' : `<tr class=bdmore><td colspan=6>
    ${Object.entries(c.links).map(([k, v]) => `<div>${esc(k)}: ${bdLink(v)}</div>`).join('')}
    ${c.body ? `<pre>${esc(c.body)}</pre>` : ''}
    ${c.log.map((e) => `<div>${cronWhen(e.ts)} <b>${esc(e.who)}</b>: ${esc(e.what)}${e.note ? ' — ' + esc(e.note) : ''}</div>`).join('')}</td></tr>`;
  return `<tr data-id=${c.id} class="${bdShut(c) ? 'off' : ''}"><td>#${c.id}</td><td>${esc(c.stage + wait)}</td>
    <td class=bdtitle title="${esc(c.title)}">${esc(c.title)}</td><td>${esc(c.author)} → ${esc(c.owner)}</td>
    <td>${cronWhen(c.updated)}</td>
    <td>${bdActs(c).map((a) => `<button data-act=${a}>${BD_ACTS[a]}</button>`).join('')}</td></tr>${more}`;
};
function bdDraw() {
  const cards = bdCards.filter((c) => bdShow(c, $('bdfilter').value));
  $('bdsay').textContent = `${cards.length} из ${bdCards.length}`;
  $('bdtable').innerHTML = cards.length ? '<tr><th></th><th>статус</th><th>карточка</th><th>от → кому</th>'
    + '<th>когда</th><th></th></tr>' + cards.map(bdRow).join('') : '<tr><td>карточек нет</td></tr>';
}
async function bdLoad() {
  try {
    const r = await fetch('api/board');
    if (!r.ok) throw new Error('ответ ' + r.status);
    ({cards: bdCards, names: bdNames} = await r.json());
  } catch (e) { $('bdsay').textContent = 'доску не получить: ' + e.message; return; }
  bdDraw();
}
function bdSync() {
  clearInterval(bdTimer); bdTimer = 0;
  if (!document.body.classList.contains('term') || drawer() !== 'board' || document.hidden) return;
  bdLoad();
  bdTimer = setInterval(bdLoad, 5000);
}
$('bdtable').onclick = async (e) => {
  const tr = e.target.closest('tr[data-id]'), b = e.target.closest('button');
  if (!tr || e.target.closest('a')) return;
  const id = +tr.dataset.id;
  if (!b) { if (!bdOpen.delete(id)) bdOpen.add(id); bdDraw(); return; }
  const op = {op: b.dataset.act, card: id};
  if (op.op === 'give' && !(op.to = (prompt('кому: ' + bdNames.join(', ')) || '').trim())) return;
  if (op.op === 'note' && !(op.text = prompt('заметка'))) return;
  if (['back', 'done', 'drop'].includes(op.op) && (op.note = prompt(BD_ACTS[op.op] + ': заметка, можно пусто', '')) === null) return;
  if (await ask('api/board', op, 'не вышло')) bdLoad();
};
$('bdnew').onclick = async () => {
  const to = (prompt('кому: ' + bdNames.join(', ')) || '').trim();
  const title = to && prompt('заголовок');
  if (!title) return;
  const text = prompt('текст, можно пусто', '') || '';
  if (await ask('api/board', {op: 'add', to, title, text}, 'не вышло')) bdLoad();
};
$('bdfilter').onchange = bdDraw;
$('bdreload').onclick = bdLoad;

function brSync() {
  const d = drawer();
  document.body.classList.toggle('dbrowser', d === 'browser');
  document.body.classList.toggle('dcron', d === 'cron');
  document.body.classList.toggle('dboard', d === 'board');
  $('bview').hidden = d !== 'browser';
  $('cview').hidden = d !== 'cron';
  $('bdview').hidden = d !== 'board';
  $('dt-term').classList.toggle('on', d === 'term');
  $('dt-br').classList.toggle('on', d === 'browser');
  $('dt-cron').classList.toggle('on', d === 'cron');
  $('dt-board').classList.toggle('on', d === 'board');
  cronSync();
  bdSync();
  if (brOn()) brOpen();
  else brClose(`шторка скрыта: term=${document.body.classList.contains('term')} drawer=${drawer()} hidden=${document.hidden}`);
}
const setDrawer = (d) => { localStorage.setItem('drawer', d); showTerm(true); };
$('dt-term').onclick = () => setDrawer('term');
$('dt-br').onclick = () => setDrawer('browser');
$('dt-cron').onclick = () => setDrawer('cron');
$('dt-board').onclick = () => setDrawer('board');
brsel.onchange = () => { localStorage.setItem('brtab', brsel.value); brClose('смена вкладки в списке'); brSync(); };
$('brback').onclick = () => brSend({t: 'back'});
// Запасной путь к клавиатуре: поле, которое проба не узнала (чужой iframe, своё
// рисованное поле ввода). focus прямо в обработчике нажатия — iOS требует жест.
$('brkbd').onclick = () => brin.focus({preventScroll: true});
// Новая вкладка — пустая, курсор сразу в адрес: на телефоне клавиатура нужна именно тут.
$('brnew').onclick = async () => {
  brurl.value = '';
  brurl.focus();
  const r = await fetch('api/browser/new', {method: 'POST'});
  if (!r.ok) { brSay('не удалось открыть вкладку'); return; }
  localStorage.setItem('brtab', (await r.json()).id);
  brClose('новая вкладка'); brSync();
};
// Закрыть текущую вкладку. WhatsApp сервер закрыть не даст (403): на ней живёт вход.
$('brx').onclick = async () => {
  const tab = localStorage.getItem('brtab');
  if (!tab) return;
  const r = await fetch('api/browser/close?tab=' + tab, {method: 'POST'});
  if (r.status === 403) { brSay('вкладку WhatsApp не закрываем'); setTimeout(() => brSay(''), 2500); return; }
  if (!r.ok) { brSay('не удалось закрыть вкладку'); return; }
  localStorage.removeItem('brtab');
  brClose('вкладка закрыта кнопкой'); brSync();
};
$('brfull').onclick = () => { document.body.classList.toggle('brfull'); };
$('brreload').onclick = () => brSend({t: 'reload'});
// Enter в адресе: на компьютере ввод сразу идёт в страницу, на телефоне клавиатура
// убирается — открытая страница не поле ввода.
brurl.onkeydown = (e) => {
  if (e.key !== 'Enter' || !brurl.value.trim()) return;
  brSend({t: 'nav', url: brurl.value});
  if (brCoarse.matches) brurl.blur(); else brin.focus();
};
document.addEventListener('visibilitychange', brSync);
new ResizeObserver(() => { brDraw(); clearTimeout(brTimer); brTimer = setTimeout(brSize, 200); }).observe(brc);

// Мышь — как есть: фокус на клике, экранной клавиатуры у компьютера нет, а печатать надо
// сразу. Палец: ведение прокручивает страницу, касание без сдвига — клик, а клавиатура
// поднимается, только если под пальцем поле ввода (проба на касании, фокус на отпускании).
let brTouch = null;
brc.onpointerdown = (e) => {
  e.preventDefault();
  try { brc.setPointerCapture(e.pointerId); } catch (_) { /* синтетическое событие без указателя */ }
  if (e.pointerType === 'touch') {
    brTouch = {x: e.clientX, y: e.clientY, moved: false};
    return;
  }
  brin.focus({preventScroll: true});
  const b = ['left', 'middle', 'right'][e.button] || 'left';
  brSend({t: 'mouse', type: 'mousePressed', ...brXY(e), button: b, clicks: e.detail || 1, mods: brMods(e)});
};
brc.onpointermove = (e) => {
  if (e.pointerType === 'touch') {
    if (!brTouch) return;
    const dy = brTouch.y - e.clientY, dx = brTouch.x - e.clientX;
    if (!brTouch.moved && Math.hypot(dx, dy) < 6) return;
    if (!brTouch.moved) brin.blur();      // прокрутка убирает клавиатуру, а не вызывает
    brTouch.moved = true;
    brSend({t: 'wheel', ...brXY(e), dx: Math.round(dx * 2), dy: Math.round(dy * 2)});
    brTouch.x = e.clientX; brTouch.y = e.clientY;
    return;
  }
  brSend({t: 'mouse', type: 'mouseMoved', ...brXY(e), button: e.buttons & 1 ? 'left' : 'none', mods: brMods(e)});
};
brc.onpointerup = (e) => {
  if (e.pointerType === 'touch') {
    if (brTouch && !brTouch.moved) {
      brSend({t: 'mouse', type: 'mousePressed', ...brXY(e), button: 'left', clicks: 1});
      brSend({t: 'mouse', type: 'mouseReleased', ...brXY(e), button: 'left', clicks: 1});
      if (brOnEdit(brXY(e))) brin.focus({preventScroll: true});
      else brin.blur();
    }
    brTouch = null;
    return;
  }
  const b = ['left', 'middle', 'right'][e.button] || 'left';
  brSend({t: 'mouse', type: 'mouseReleased', ...brXY(e), button: b, clicks: e.detail || 1, mods: brMods(e)});
  // Ещё раз после отпускания: если браузер по умолчанию увёл фокус с поля на нажатии
  // (Safari, ввод не доходил 2026-10-19), здесь он возвращается.
  brin.focus({preventScroll: true});
};
brc.oncontextmenu = (e) => e.preventDefault();
brc.onwheel = (e) => { e.preventDefault(); brSend({t: 'wheel', ...brXY(e), dx: Math.round(e.deltaX), dy: Math.round(e.deltaY), mods: brMods(e)}); };
brin.onkeydown = (e) => {
  // Unidentified/Process — так Android и IME сообщают «символ придёт через input».
  if (e.key === 'Unidentified' || e.key === 'Process') return;
  const combo = (e.ctrlKey || e.metaKey) && e.key.toLowerCase() !== 'v';
  if (e.key.length > 1 || combo) {
    e.preventDefault();
    brSend({t: 'key', key: e.key, code: e.code, vk: e.keyCode, mods: brMods(e)});
  }
};
brin.oninput = (e) => {
  if (e.inputType === 'deleteContentBackward') brSend({t: 'key', key: 'Backspace', code: 'Backspace', vk: 8});
  else if (brin.value) brSend({t: 'text', text: brin.value});
  brin.value = '';
};

// Вкладка «браузер» есть, только если сервер его видит.
brTabs().then((tabs) => {
  $('dt-br').hidden = !tabs;
  if (localStorage.getItem('term') === '1') showTerm(true);
});

// Правый сайдбар спрятан по умолчанию, в отличие от левого: сессии нужны каждый заход,
// а дерево файлов — под задачу. Открыли хоть раз — состояние запоминается, и правило
// дефолта больше не действует.
document.body.classList.toggle('rfolded', localStorage.getItem('rfolded') !== '0');
$('rfold').onclick = () => {
  const on = !document.body.classList.contains('rfolded');
  document.body.classList.toggle('rfolded', on);
  localStorage.setItem('rfolded', on ? '1' : '0');
};
// Создание в открытом каталоге: файл открывается редактором, папка открывается в
// дереве — в обоих случаях оказываешься там, где только что создал. Удаляет крестик на
// строке дерева, но только файл и пустую папку; переименование по-прежнему к claude в
// соседней панели.
const create = (folder) => async () => {
  const name = prompt((folder ? 'имя папки в ' : 'имя файла в ') + (atDir || '?'));
  if (!name || !name.trim()) return;
  const made = await ask('api/new', { dir: atDir, name: name.trim(), folder }, 'не создать');
  if (!made) return;
  if (folder) return openDir(made.path).catch(treeFail);
  await openDir(atDir).catch(treeFail);
  addPane({ pane: uid(), file: made.path });
};

// Дерево перечитывает только себя: claude создаёт и удаляет файлы у себя в панели, и
// без этого приходилось перезагружать всю страницу, теряя раскладку окон.
$('rescan').onclick = () => openDir(atDir || $('root').value).catch(treeFail);
$('newfile').onclick = create(false);
$('newdir').onclick = create(true);

$('root').onchange = () => {
  localStorage.setItem('root', $('root').value);
  openDir($('root').value).catch(treeFail);
};

$('reload').onclick = () => location.reload();
$('find').oninput = scheduleFind;
$('empty').querySelector('.list').onclick = () => $('fold').click();
loadModels();
loadRoots().catch(treeFail);
loadTree().then(() => {
  // Оттенки панелей из localStorage: раздаём отсутствующие и разводим совпавшие.
  spreadHues();
  save();
  // Ключ читаем до отрисовки, а не в строке ниже: `drawPane` поднимает каждое окно
  // («новое окно — сверху»), и каждый такой подъём перезаписывает `front` собой. К концу
  // цикла там лежало последнее нарисованное окно, а не то, что подняли до F5.
  const saved = localStorage.getItem('front');
  panes.forEach(p => { p.next = 0; drawPane(p); });
  // Кто впереди после F5 — то же окно, что было поднято до неё. `act` держит z-index,
  // но живёт только в DOM, поэтому поднятое запоминается отдельно (`front` выше).
  // Именно `raise`, а не `focus`: разворот за время цикла никуда не уехал и лежит там,
  // где его оставили, — передавать нечего.
  const front = frontPane(panes, saved);
  if (front) raise(document.getElementById('pane-' + front.pane));
  // Ссылка из уведомления бота (`notify`): `?project=…&session=…` открывает разговор
  // окном. Адрес чистим сразу, иначе F5 открывал бы его снова.
  const want = new URLSearchParams(location.search);
  if (want.get('session')) {
    addPane({ pane: uid(), project: want.get('project'), session: want.get('session'), next: 0 });
    history.replaceState(null, '', location.pathname);
  }
  tick();
});
setInterval(tick, 3000);

// ponytail: временная диагностика (2026-11-22) — «отправить» на iOS со второго тапа,
// когда курсор рядом. Включается `?tap` в адресе, печатает события касания поверх
// страницы. Убрать, как причина найдена.
function tapLog() {
  if (document.getElementById('taplog')) return;
  const box = document.createElement('pre');
  box.id = 'taplog';
  box.style.cssText = 'position:fixed;top:0;left:0;right:0;z-index:99999;margin:0;' +
    'font:11px monospace;background:#000c;color:#0f0;pointer-events:none;max-height:45vh;overflow:hidden';
  document.body.append(box);
  const t0 = Date.now();
  const log = (s) => { box.textContent = (`${Date.now() - t0} ${s}\n` + box.textContent).slice(0, 3000); };
  // Лог уезжает вместе с промптом: скриншот с телефона до ассистента не доходил.
  window.tapDump = () => '\n\n[tap]\n' + box.textContent.split('\n').slice(0, 40).reverse().join('\n');
  for (const ev of ['touchstart', 'touchend', 'touchcancel', 'pointerdown', 'pointerup',
                    'pointercancel', 'click', 'focusout', 'selectionchange']) {
    document.addEventListener(ev, (e) => {
      const x = e.target, a = document.activeElement;
      const t = e.changedTouches && e.changedTouches[0];
      log(`${ev} ${x.tagName || '#doc'}.${x.className || ''}` +
        (t ? ` @${t.clientX | 0},${t.clientY | 0}` : '') +
        (a && a.tagName === 'TEXTAREA' ? ` caret=${a.selectionStart}` : ''));
    }, true);
  }
}
