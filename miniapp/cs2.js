'use strict';
const $ = id => document.getElementById(id);
let items = [], limit = 32, alphabetical = false, unavailable = '';
const wears = ['Factory New','Minimal Wear','Field-Tested','Well-Worn','Battle-Scarred'];

function parse(item) {
  const wear = wears.find(w => item.name.endsWith('(' + w + ')')) || '';
  const base = wear ? item.name.slice(0, -wear.length - 3) : item.name;
  const [model, finish] = base.split(' | ');
  const series = ['StatTrak™','Souvenir'].find(s => model.includes(s)) || 'Обычная';
  return {...item, wear, finish, model, series, weapon:model.replace(series,'').replace('★','').trim()};
}

function card(item) {
  const el = $('card').content.firstElementChild.cloneNode(true);
  const number = '#' + item.number;
  el.querySelector('b').textContent = number;
  el.querySelector('small').textContent = item.wear;
  el.querySelector('span').textContent = item.model;
  el.querySelector('h2').textContent = item.finish || 'Vanilla';
  const img = el.querySelector('img');
  img.alt = item.name;
  img.src = item.image;
  const btn = el.querySelector('button'), label = el.querySelector('em');
  const normal = 'Скопировать ' + number;
  label.textContent = normal;
  btn.onclick = async () => {
    try {
      await navigator.clipboard.writeText(number);
      btn.classList.add('copied');
      label.textContent = 'Скопировано';
      setTimeout(() => { btn.classList.remove('copied'); label.textContent = normal; }, 1800);
    } catch { window.prompt('Скопируйте номер для чата FunPay', number); }
  };
  return el;
}

function render() {
  const q = $('search').value.toLowerCase().trim();
  const matches = items.filter(i => ['weapon','wear','series'].every(key => !$(key).value || $(key).value === i[key])
    && (q.startsWith('#') ? '#' + i.number === q : i.name.toLowerCase().includes(q)));
  matches.sort((a,b) => alphabetical ? a.name.localeCompare(b.name) : a.number - b.number);
  $('cards').replaceChildren(...matches.slice(0,limit).map(card));
  $('more').hidden = limit >= matches.length;
  $('count').textContent = 'Скины · ' + matches.length;
  $('empty').textContent = unavailable || (matches.length ? '' : 'Нет совпадений. Измените фильтры.');
}
$('more').onclick = () => { limit += 32; render(); };
$('sort').onclick = () => {
  alphabetical = !alphabetical;
  $('sort').textContent = alphabetical ? 'По названию ↓' : 'По номеру ↓';
  render();
};
const controls = document.querySelectorAll('input,select');
controls.forEach(c => c.oninput = () => { limit = 32; render(); });
$('reset').onclick = () => { controls.forEach(c => c.value = ''); limit = 32; render(); };

async function load() {
  try {
    const response = await fetch(location.pathname.replace(/\/$/,'') + '/data', {cache:'no-store'});
    const data = await response.json();
    if (data.offline || !response.ok) throw Error();
    items = data.items.map(parse);
    unavailable = '';
    for (const key of ['weapon','wear']) {
      const current = $(key).value;
      $(key).length = 1;
      const options = new Set(items.map(i => i[key]).filter(Boolean));
      for (const value of (key === 'wear' ? wears.filter(w=>options.has(w)) : [...options].sort())) {
        $(key).add(new Option(value,value));
      }
      if (options.has(current)) $(key).value = current;
    }
    $('state').textContent = data.demo ? 'Деморежим' : 'Обновлено в ' +
      new Date(data.updated*1000).toLocaleTimeString('ru-RU',{hour:'2-digit',minute:'2-digit'});
    if (data.demo) {
      $('guide').textContent = 'Пример витрины. Здесь можно проверить фильтры и копирование номера. Для заказа откройте ссылку из лота продавца.';
    } else {
      $('shop').hidden = false;
      $('shop').href = 'https://funpay.com/users/' + data.seller + '/';
      $('shop').textContent = 'К продавцу ↗';
    }
  } catch {
    items = [];
    $('state').textContent = 'Пауза';
    unavailable = 'Витрина временно недоступна. Проверьте ссылку или вернитесь к продавцу на FunPay.';
  }
  render();
}
load();
setInterval(() => { if (!document.hidden) load(); }, 180000);
