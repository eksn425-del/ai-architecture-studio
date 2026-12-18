(() => {
  'use strict';
  const $ = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  document.documentElement.classList.add('js');

  const menu = $('.menu');
  const nav = $('#navigation');
  menu.hidden = false;
  function setMenu(open) {
    menu.setAttribute('aria-expanded', String(open));
    nav.classList.toggle('open', open);
  }
  menu.addEventListener('click', event => {
    const open = !nav.classList.contains('open');
    setMenu(open);
    if (open && event.detail === 0) nav.querySelector('a').focus();
  });
  document.addEventListener('click', event => {
    if (!menu.contains(event.target)) setMenu(false);
  });
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && nav.classList.contains('open')) {
      setMenu(false);
      menu.focus();
    }
  });
  document.addEventListener('focusin', event => {
    if (!nav.contains(event.target) && event.target !== menu) setMenu(false);
  });
  matchMedia('(max-width:760px)').addEventListener('change', () => setMenu(false));

  const locations = all('#navigation a').map(link => ({link, target: $(link.hash)}));
  let current;
  function markSection() {
    const section = locations.filter(entry => entry.target.getBoundingClientRect().top <= innerHeight * .3).pop();
    if (section && section !== current) {
      current?.link.removeAttribute('aria-current');
      section.link.setAttribute('aria-current', 'location');
      current = section;
    }
  }
  addEventListener('scroll', markSection, {passive:true});
  addEventListener('resize', markSection);
  markSection();

  const guide = $('#guide');
  all('[data-guide]').forEach(trigger => trigger.addEventListener('click', event => {
    event.preventDefault();
    guide.showModal();
    guide.scrollTop = 0;
  }));
  guide.querySelector('a').addEventListener('click', () => guide.close());
  guide.addEventListener('click', event => {
    if (event.target !== guide) return;
    const rect = guide.getBoundingClientRect();
    if (event.clientX < rect.left || event.clientX > rect.right ||
        event.clientY < rect.top || event.clientY > rect.bottom) guide.close();
  });
  if (location.hash === '#guide') guide.showModal();

  function switcher(selector, panels, changed) {
    const group = $(selector);
    const buttons = all(selector + ' button');
    function select(index) {
      buttons.forEach((button, i) => {
        button.setAttribute('aria-pressed', String(i === index));
        panels[i].hidden = i !== index;
      });
      changed?.(index);
    }
    buttons.forEach((button, i) => {
      button.addEventListener('click', () => select(i));
      button.addEventListener('keydown', event => {
        if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault();
        const next = (i + (event.key === 'ArrowRight' ? 1 : -1) + buttons.length) % buttons.length;
        buttons[next].focus();
        select(next);
      });
    });
    select(0);
    group.hidden = false;
  }
  switcher('.views', all('.model'), i => { $('.plate b').textContent = 'FIG. 0' + (i + 1); });
  switcher('.case-nav', all('.study'));

  all('.compare').forEach(frame => {
    const control = frame.querySelector('input');
    function update() {
      const value = control.valueAsNumber;
      frame.style.setProperty('--split', value + '%');
      frame.querySelector('.old-label').hidden = value < 20;
      frame.querySelector('.new-label').hidden = value > 80;
      control.setAttribute('aria-valuetext', '改前 ' + value + '%，改后 ' + (100 - value) + '%');
    }
    control.addEventListener('input', update);
    update();
  });
})();
