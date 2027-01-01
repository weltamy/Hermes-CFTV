/* Carregamento sutil entre paginas (estilos em static/css/carregando.css).
   Clique num link interno ou envio de formulario:
     0 ms    barra fina no topo + conteudo atual esmaecido
     300 ms  esqueleto (cartoes e linhas cinza) sobre a area de conteudo
     pagina nova: a barra completa e some, o conteudo entra com fade.
   Fica de fora: nova aba, download (/relatorios/exportar/...), /api, /static,
   ancora na mesma pagina e elementos com data-sem-carregar. */
(function () {
  'use strict';

  var ESQUELETO_APOS_MS = 300;
  var DESISTE_APOS_MS = 30000;   // nada navegou (ex.: download): volta ao normal
  var CHAVE = 'hermes_nav';
  var ROTAS_SEM_CARREGAR = /^\/(api|static)\/|\/exportar\//;
  var MOLDE = (function () {
    var card = '<div class="hc-card"><i class="hc-osso hc-num"></i><i class="hc-osso hc-rot"></i></div>';
    var linha = '<div class="hc-linha"><i class="hc-osso"></i><i class="hc-osso"></i><i class="hc-osso"></i><i class="hc-osso"></i></div>';
    return '<div class="hc-kpis">' + card + card + card + card + '</div>' +
      '<div class="hc-card"><i class="hc-osso hc-tit"></i>' +
      linha + linha + linha + linha + linha + linha + linha + linha + '</div>';
  })();

  var reduzMovimento = !!(window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches);
  var barra = null;
  var timers = [];
  var ativo = false;

  function areaConteudo() {
    return document.querySelector('.main > .content') || document.querySelector('main.main') ||
      document.querySelector('main') || document.querySelector('.content');
  }

  function pegarBarra() {
    if (!barra) {
      barra = document.createElement('div');
      barra.className = 'hc-barra';
      barra.setAttribute('role', 'progressbar');
      barra.setAttribute('aria-label', 'Carregando p\u00e1gina');
      document.body.appendChild(barra);
    }
    return barra;
  }

  function limparTimers() {
    timers.forEach(clearTimeout);
    timers = [];
  }

  function gravarInicio() {
    try { sessionStorage.setItem(CHAVE, String(Date.now())); } catch (e) { /* modo privado */ }
  }

  function lerEApagarInicio() {
    try {
      var t = Number(sessionStorage.getItem(CHAVE)) || 0;
      sessionStorage.removeItem(CHAVE);
      return t;
    } catch (e) {
      return 0;
    }
  }

  function mostrarEsqueleto() {
    var area = areaConteudo();
    if (!area) return;
    var r = area.getBoundingClientRect();
    var topo = Math.max(r.top, 0);
    var base = Math.min(r.bottom, window.innerHeight);
    if (base - topo < 80 || r.width < 160) return;
    var el = document.createElement('div');
    el.className = 'hc-esqueleto';
    el.setAttribute('aria-hidden', 'true');
    el.style.top = topo + 'px';
    el.style.left = r.left + 'px';
    el.style.width = r.width + 'px';
    el.style.height = (base - topo) + 'px';
    el.innerHTML = MOLDE;  // texto fixo, sem dado do usuario
    document.body.appendChild(el);
  }

  function iniciar() {
    if (ativo) return;
    ativo = true;
    limparTimers();
    var b = pegarBarra();
    b.className = 'hc-barra';
    b.style.width = '';
    void b.offsetWidth;  // reinicia a transicao
    b.classList.add('hc-indo');
    var area = areaConteudo();
    if (area) area.classList.add('hc-esmaecido');
    gravarInicio();
    timers.push(setTimeout(mostrarEsqueleto, ESQUELETO_APOS_MS));
    timers.push(setTimeout(cancelar, DESISTE_APOS_MS));
  }

  function cancelar() {
    limparTimers();
    ativo = false;
    if (barra) barra.className = 'hc-barra';
    var area = areaConteudo();
    if (area) area.classList.remove('hc-esmaecido');
    document.querySelectorAll('.hc-esqueleto').forEach(function (el) { el.remove(); });
    lerEApagarInicio();
  }

  function concluirNaPaginaNova() {
    var inicio = lerEApagarInicio();
    if (!inicio || Date.now() - inicio > DESISTE_APOS_MS) return;
    var b = pegarBarra();
    b.style.width = '82%';
    void b.offsetWidth;
    b.classList.add('hc-fim');
    setTimeout(function () { b.className = 'hc-barra'; b.style.width = ''; }, 500);
    var area = areaConteudo();
    if (area && !reduzMovimento) {
      area.classList.add('hc-entra');
      setTimeout(function () { area.classList.remove('hc-entra'); }, 400);
    }
  }

  function urlInterna(href) {
    var u;
    try { u = new URL(href, location.href); } catch (e) { return null; }
    if (u.origin !== location.origin) return null;
    if (ROTAS_SEM_CARREGAR.test(u.pathname)) return null;
    return u;
  }

  function linkNavega(a, ev) {
    if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return false;
    if (a.target && a.target !== '_self') return false;
    if (a.hasAttribute('download') || a.closest('[data-sem-carregar]')) return false;
    var href = a.getAttribute('href');
    if (!href || href.charAt(0) === '#' || /^(javascript|mailto|tel):/i.test(href)) return false;
    var u = urlInterna(a.href);
    if (!u) return false;
    if (u.pathname === location.pathname && u.search === location.search && u.hash) return false;
    return true;
  }

  function formNavega(f) {
    if (f.target && f.target !== '_self') return false;
    if (f.closest('[data-sem-carregar]')) return false;
    if ((f.getAttribute('method') || '').toLowerCase() === 'dialog') return false;
    return !!urlInterna(f.getAttribute('action') || location.href);
  }

  // Os handlers da pagina rodam antes (fase de bolha); o setTimeout espera o fim do
  // despacho, entao um preventDefault feito por qualquer outro handler e respeitado.
  document.addEventListener('click', function (ev) {
    var a = ev.target.closest && ev.target.closest('a[href]');
    if (!a || !linkNavega(a, ev)) return;
    setTimeout(function () { if (!ev.defaultPrevented) iniciar(); }, 0);
  });

  document.addEventListener('submit', function (ev) {
    var f = ev.target;
    if (!f || !formNavega(f)) return;
    setTimeout(function () { if (!ev.defaultPrevented) iniciar(); }, 0);
  });

  // Voltar/avancar com a pagina guardada no cache do navegador: limpa o estado.
  window.addEventListener('pageshow', function (ev) { if (ev.persisted) cancelar(); });

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', concluirNaPaginaNova);
  } else {
    concluirNaPaginaNova();
  }
})();
