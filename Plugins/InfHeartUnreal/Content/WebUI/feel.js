/* SLOPYDEV touch response. Visual only: it never reads or changes app state, so app.js works the same without it. */
(function () {
  'use strict';

  const LIT_CARDS = '.starter-card, .ns-item, .choice-opt';
  const RIPPLE_BUTTONS = '.btn-accent-xs, .btn-accent-sm, .btn-primary, .ns-go-btn, .btn-send';
  const SPRING = 'cubic-bezier(0.34, 1.7, 0.5, 1)';
  const calm = window.matchMedia('(prefers-reduced-motion: reduce)');

  const closest = (target, selector) => (target instanceof Element ? target.closest(selector) : null);

  function pointIn(el, event) {
    const box = el.getBoundingClientRect();
    return { x: event.clientX - box.left, y: event.clientY - box.top, width: box.width };
  }

  // A light on the card under the pointer. At most one style write per frame.
  let lastMove = null;
  function moveLight() {
    const event = lastMove;
    lastMove = null;
    const card = closest(event.target, LIT_CARDS);
    if (!card) return;
    const at = pointIn(card, event);
    card.style.setProperty('--mx', `${at.x}px`);
    card.style.setProperty('--my', `${at.y}px`);
  }
  document.addEventListener('pointermove', (event) => {
    if (!lastMove) requestAnimationFrame(moveLight);
    lastMove = event;
  }, { passive: true });

  // A ripple from the exact point that was pressed.
  document.addEventListener('pointerdown', (event) => {
    const button = closest(event.target, RIPPLE_BUTTONS);
    if (!button || button.disabled || calm.matches) return;
    const at = pointIn(button, event);
    button.style.setProperty('--press-x', `${at.x}px`);
    button.style.setProperty('--press-y', `${at.y}px`);
    button.animate(
      [{ transform: 'scale(0)', opacity: 0.6 }, { transform: `scale(${Math.max(4, at.width / 5)})`, opacity: 0 }],
      { duration: 520, easing: 'cubic-bezier(0.22, 1, 0.36, 1)', pseudoElement: '::after' }
    );
  }, { passive: true });

  // Switches give a small bounce when they change.
  document.addEventListener('change', (event) => {
    const label = closest(event.target, '.c-toggle');
    if (!label || calm.matches) return;
    label.animate([{ transform: 'scale(0.9)' }, { transform: 'scale(1)' }], { duration: 380, easing: SPRING });
  });

  // The chat box gives a small nudge when a message goes off, by click or by Enter.
  const transcript = document.getElementById('transcript');
  const composer = document.getElementById('composerCard');
  if (transcript && composer) {
    new MutationObserver((changes) => {
      const isSent = changes.some((change) => [...change.addedNodes].some(
        (node) => node instanceof Element && node.classList.contains('msg-user')
      ));
      if (!isSent || calm.matches) return;
      composer.animate(
        [{ transform: 'scale(1)' }, { transform: 'scale(0.988)' }, { transform: 'scale(1)' }],
        { duration: 340, easing: SPRING }
      );
    }).observe(transcript, { childList: true });
  }

  // The desk pet. It is busy whenever one of the app's own "working" strips is on screen.
  const PET_HIDDEN_KEY = 'slopydev_pet_hidden';
  const DONE_MS = 2600;
  const PAT_MS = 1000;
  const pet = document.getElementById('slopyPet');
  const workStrips = ['activityStrip', 'direct3dJobStrip'].map((id) => document.getElementById(id)).filter(Boolean);

  function readPetHidden() {
    try { return localStorage.getItem(PET_HIDDEN_KEY) === '1'; } catch (_) { return false; }
  }

  function showPetFor(className, ms) {
    pet.classList.remove(className);
    void pet.offsetWidth; // Restarts the animation when it is still playing.
    pet.classList.add(className);
    return setTimeout(() => pet.classList.remove(className), ms);
  }

  if (pet && workStrips.length) {
    let doneTimer = 0;
    const followWork = () => {
      const isBusy = workStrips.some((strip) => !strip.classList.contains('hidden'));
      const wasBusy = pet.classList.contains('is-working');
      if (isBusy === wasBusy) return;
      clearTimeout(doneTimer);
      pet.classList.remove('is-done');
      pet.classList.toggle('is-working', isBusy);
      if (wasBusy) doneTimer = showPetFor('is-done', DONE_MS);
    };
    const watcher = new MutationObserver(followWork);
    workStrips.forEach((strip) => watcher.observe(strip, { attributes: true, attributeFilter: ['class'] }));
    followWork();

    let patTimer = 0;
    pet.addEventListener('click', () => {
      clearTimeout(patTimer);
      patTimer = showPetFor('is-patted', PAT_MS);
    });

    pet.classList.toggle('is-away', readPetHidden());
    document.addEventListener('slopydev:toggle-pet', () => {
      const isHidden = pet.classList.toggle('is-away');
      try { localStorage.setItem(PET_HIDDEN_KEY, isHidden ? '1' : '0'); } catch (_) { /* Lasts for this session only. */ }
    });
  }
})();
