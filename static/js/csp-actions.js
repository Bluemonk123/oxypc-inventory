/* Inline-handler replacement (Data Security Checklist C9, 2026-12-05).
 *
 * The browser security policy no longer lets inline onclick="..." code run.
 * Templates write the same call as data attributes instead:
 *
 *   <button data-on-click="openModal" data-args-click='["A-1", {"$":"this"}]'>
 *   <form   data-on-submit="@confirm" data-args-submit='["Delete this?"]'>
 *
 * data-on-<event>   a global function name (dotted names work: "Obj.fn") or
 *                   a built-in: @confirm @submit @print @back @stop @select @goto
 * data-args-<event> JSON array of arguments; {"$":"this"} is the element,
 *                   {"$":"event"} the event, {"$":"this.value"} / "this.checked" /
 *                   "this.form" / "this.dataset.x" the element's values.
 * data-ret-<event>  "1": the function returning false cancels the default action
 *                   (old `return fn()`); "0": always cancel (old `fn(); return false`).
 *
 * Only named functions run, never code from the page, so text injected into a
 * page can't execute. One listener per event type on the document (capture)
 * also covers rows added later by JS.
 */
(function () {
  'use strict';
  if (window.__oxyCspActions) return;
  window.__oxyCspActions = true;

  var BUBBLING = ['click', 'dblclick', 'change', 'input', 'submit', 'keyup', 'keydown', 'keypress',
                  'paste', 'mouseover', 'mouseout', 'reset', 'search'];
  // event that doesn't bubble -> DOM event we listen for (target element only)
  var TARGET_ONLY = { focus: 'focusin', blur: 'focusout', load: 'load', error: 'error',
                      mouseenter: 'mouseover', mouseleave: 'mouseout' };

  function resolve(name) {
    var parts = name.split('.'), ctx = window, obj = window;
    for (var i = 0; i < parts.length; i++) {
      ctx = obj;
      obj = obj == null ? undefined : obj[parts[i]];
    }
    return typeof obj === 'function' ? { fn: obj, ctx: parts.length > 1 ? ctx : window } : null;
  }

  function argValue(a, el, ev) {
    if (a && typeof a === 'object' && !Array.isArray(a) && typeof a.$ === 'string') {
      var k = a.$;
      if (k === 'this') return el;
      if (k === 'event') return ev;
      if (k === 'this.value') return el.value;
      if (k === 'this.checked') return el.checked;
      if (k === 'this.form') return el.form;
      if (k.indexOf('this.dataset.') === 0) return el.dataset[k.slice(13)];
    }
    return a;
  }

  function confirmText(el, msg) { return msg != null ? msg : (el.getAttribute('data-confirm') || 'Are you sure?'); }
  var BUILTIN = {
    // message from the args, or from data-confirm="..." (lets Jinja {% if %} build it)
    '@confirm': function (ev, el, msg) { return window.confirm(confirmText(el, msg)); },
    // confirm, then submit another form by id (delete buttons outside their form)
    '@confirm-submit': function (ev, el, formId) {
      ev.preventDefault();
      if (window.confirm(confirmText(el))) { var f = document.getElementById(formId); if (f) f.submit(); }
    },
    // first click only changes the label ("Click again to apply"); second click goes ahead
    '@twice': function (ev, el, label) {
      if (el.dataset.ok) return;
      el.dataset.ok = '1'; el.textContent = label || 'Click again to confirm';
      ev.preventDefault();
    },
    // on submit: disable the form's button and show a spinner (+ optional text)
    '@busy': function (ev, el, text) {
      var b = el.querySelector('button[type=submit]') || el.querySelector('button');
      if (!b) return;
      b.disabled = true;
      b.innerHTML = '<span class="spinner-border spinner-border-sm"></span>';
      if (text) b.appendChild(document.createTextNode(' ' + text));
    },
    '@clear-fields': function (ev, el) {
      var names = Array.prototype.slice.call(arguments, 2);
      names.forEach(function (n) { if (el.form && el.form[n]) el.form[n].value = ''; });
    },
    '@hide-parent': function (ev, el) { if (el.parentElement) el.parentElement.classList.add('d-none'); },
    '@click-id': function (ev, el, id) { var t = document.getElementById(id); if (t) t.click(); },
    '@enter-click': function (ev, el, id) {
      if (ev.key !== 'Enter') return;
      ev.preventDefault(); var t = document.getElementById(id); if (t) t.click();
    },
    '@enter-call': function (ev, el, fnName) {
      if (ev.key !== 'Enter') return;
      var r = resolve(fnName); if (r) r.fn.call(r.ctx);
    },
    '@prevent': function (ev) { ev.preventDefault(); },
    '@hover-swap': function (ev, el, from, to) { if (!el.disabled) el.classList.replace(from, to); },
    '@submit': function (ev, el) { if (el.form) el.form.submit(); },
    '@print': function () { window.print(); },
    '@back': function () { window.history.back(); },
    '@stop': function (ev) { ev.stopPropagation(); },
    '@select': function (ev, el) { if (el.select) el.select(); },
    '@goto': function (ev, el, prefix) { window.location.href = prefix + el.value; }
  };

  function run(el, evt, ev) {
    var name = el.getAttribute('data-on-' + evt);
    if (!name) return;
    var raw = el.getAttribute('data-args-' + evt), args = [];
    if (raw) {
      try { args = JSON.parse(raw); } catch (e) { console.error('data-args-' + evt + ' is not valid JSON', el, e); return; }
    }
    args = args.map(function (a) { return argValue(a, el, ev); });
    var ret = el.getAttribute('data-ret-' + evt), result;
    if (name.charAt(0) === '@') {
      var b = BUILTIN[name];
      if (!b) { console.error('Unknown action ' + name, el); return; }
      result = b.apply(el, [ev, el].concat(args));
      if (name === '@confirm') {
        if (result === false) { ev.preventDefault(); ev.stopImmediatePropagation(); }
        return;
      }
    } else {
      var r = resolve(name);
      if (!r) { console.error('data-on-' + evt + ': function ' + name + ' not found', el); return; }
      result = r.fn.apply(r.ctx, args);
    }
    if (ret === '0' || (ret === '1' && result === false)) ev.preventDefault();
  }

  // stopPropagation() called by a handler must stop the event past THAT element
  // (as with inline handlers), not stop it reaching its target. We run during the
  // capture phase, so record the call and stop the event when it bubbles out.
  function dispatch(evt, ev, targetOnly) {
    var t = ev.target;
    if (!t || t.nodeType !== 1) t = t && t.parentElement;
    if (!t) return;
    var stoppedAt = null, realStop = ev.stopPropagation;
    ev.stopPropagation = function () { stoppedAt = stoppedAt || current; };
    var current = null;
    try {
      if (targetOnly) {
        if (evt === 'mouseenter' || evt === 'mouseleave') {
          var rel = ev.relatedTarget;
          var el = t.closest('[data-on-' + evt + ']');
          if (el && !(rel && el.contains(rel))) { current = el; run(el, evt, ev); }
        } else if (t.hasAttribute('data-on-' + evt)) {
          current = t; run(t, evt, ev);
        }
      } else {
        for (var n = t; n && n.nodeType === 1; n = n.parentElement) {
          if (n.hasAttribute('data-on-' + evt)) {
            current = n; run(n, evt, ev);
            if (stoppedAt) break;
          }
        }
      }
    } finally {
      ev.stopPropagation = realStop;
    }
    if (stoppedAt) {
      stoppedAt.addEventListener(ev.type, function h(e) {
        if (e === ev) realStop.call(e);
        stoppedAt.removeEventListener(ev.type, h);
      });
    }
  }

  // For HTML built in JS: data-args-click='${oxyArgs(id, name, oxyArgs.THIS)}'
  // (JSON escaped for a single-quoted attribute).
  window.oxyArgs = function () {
    return JSON.stringify(Array.prototype.slice.call(arguments))
      .replace(/&/g, '&amp;').replace(/'/g, '&#39;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  };
  window.oxyArgs.THIS = { $: 'this' };
  window.oxyArgs.EVENT = { $: 'event' };
  window.oxyArgs.VALUE = { $: 'this.value' };

  BUBBLING.forEach(function (evt) {
    document.addEventListener(evt, function (ev) { dispatch(evt, ev, false); }, true);
  });
  Object.keys(TARGET_ONLY).forEach(function (evt) {
    document.addEventListener(TARGET_ONLY[evt], function (ev) { dispatch(evt, ev, true); }, true);
  });
})();
