/* Confirmacao no tema do painel, no lugar do confirm() nativo.
   Carregado por base.html, relatorios/base_rel.html e mobile/dvr.html. Traz o proprio CSS e markup (criados na 1a chamada) e
   usa as variaveis do tema da pagina, com fallback para as que o mobile nao define.

   hcConfirmar({titulo, sub, mensagem, textoOk, icone, perigo}) -> Promise<boolean>
   true so no botao de confirmar; Cancelar, Esc e clique fora dao false.
   Foco inicial no Cancelar: Enter nao confirma por engano. */
(function () {
  "use strict";

  const CSS = `
.hc-overlay{position:fixed;inset:0;z-index:100001;background:rgba(15,23,42,.45);backdrop-filter:blur(3px);-webkit-backdrop-filter:blur(3px);display:flex;align-items:center;justify-content:center;padding:20px;}
[data-theme="dark"] .hc-overlay,.hc-overlay.hc-escuro{background:rgba(0,0,0,.6);}
.hc-box{background:var(--surface,#161b22);border:1px solid var(--border2,#30363d);border-radius:var(--radius2,14px);box-shadow:var(--shadow2,0 4px 16px rgba(0,0,0,.5)),0 20px 50px rgba(0,0,0,.18);width:100%;max-width:400px;font-family:var(--sans,system-ui,sans-serif);color:var(--text,#e6edf3);overflow:hidden;}
.hc-head{display:flex;gap:12px;align-items:flex-start;padding:18px 20px 6px;}
.hc-ico{width:36px;height:36px;border-radius:50%;flex-shrink:0;display:flex;align-items:center;justify-content:center;font-size:17px;background:var(--warn-lt,rgba(251,191,36,.12));color:var(--warn,#fbbf24);}
.hc-box.perigo .hc-ico{background:var(--danger-lt,rgba(248,113,113,.12));color:var(--danger,#f87171);}
.hc-tit{font-family:var(--display,inherit);font-size:15px;font-weight:700;color:var(--text,#e6edf3);line-height:1.3;}
.hc-sub{font-size:12px;color:var(--text3,#6e7681);margin-top:2px;font-family:var(--mono,monospace);}
.hc-msg{padding:6px 20px 18px 68px;font-size:13px;line-height:1.5;color:var(--text2,#8b949e);white-space:pre-line;}
.hc-foot{display:flex;justify-content:flex-end;gap:8px;padding:12px 20px;background:var(--surface2,#1c2230);border-top:1px solid var(--border,#21262d);}
.hc-btn{display:inline-flex;align-items:center;justify-content:center;height:34px;padding:0 16px;border-radius:var(--radius,8px);font-family:var(--sans,system-ui,sans-serif);font-size:12.5px;font-weight:600;line-height:1;cursor:pointer;border:1px solid transparent;transition:all .12s;}
.hc-cancelar{background:var(--surface,#161b22);color:var(--text2,#8b949e);border-color:var(--border2,#30363d);}
.hc-cancelar:hover{background:var(--bg,#0d1117);color:var(--text,#e6edf3);}
.hc-ok{background:var(--warn,#fbbf24);border-color:var(--warn,#fbbf24);color:#fff;}
.hc-ok:hover{filter:brightness(.93);}
.hc-box.perigo .hc-ok{background:var(--danger,#f87171);border-color:var(--danger,#f87171);}
[data-theme="dark"] .hc-ok,.hc-escuro .hc-ok{color:#0d1117;}
@media (pointer:coarse){.hc-btn{height:44px;padding:0 20px;font-size:14px;}.hc-msg{font-size:14px;}}
@media (max-width:420px){.hc-msg{padding-left:20px;}.hc-foot .hc-btn{flex:1;}}
`;

  const HTML = `
<div class="hc-box" role="alertdialog" aria-modal="true" aria-labelledby="hc-tit" aria-describedby="hc-msg">
  <div class="hc-head">
    <div class="hc-ico"></div>
    <div><div class="hc-tit" id="hc-tit"></div><div class="hc-sub"></div></div>
  </div>
  <div class="hc-msg" id="hc-msg"></div>
  <div class="hc-foot">
    <button type="button" class="hc-btn hc-cancelar">Cancelar</button>
    <button type="button" class="hc-btn hc-ok"></button>
  </div>
</div>`;

  let overlay = null;

  function montar() {
    if (overlay) return overlay;
    const st = document.createElement("style");
    st.textContent = CSS;
    document.head.appendChild(st);
    overlay = document.createElement("div");
    overlay.className = "hc-overlay";
    overlay.id = "hc-overlay";
    overlay.style.display = "none";
    overlay.innerHTML = HTML;
    // Pagina sem data-theme (mobile, so escuro): usa o fundo e o texto do botao do tema escuro
    if (!document.documentElement.hasAttribute("data-theme")) overlay.classList.add("hc-escuro");
    return overlay;
  }

  // Em tela cheia (Fullscreen API, ex.: player do Monitoramento) so o elemento em tela cheia aparece:
  // o modal precisa estar dentro dele.
  function anexar(ov) {
    const pai = document.fullscreenElement || document.webkitFullscreenElement || document.body;
    if (ov.parentNode !== pai) pai.appendChild(ov);
  }

  window.hcConfirmar = function (o) {
    o = o || {};
    const ov = montar();
    anexar(ov);
    const q = sel => ov.querySelector(sel);
    const ok = q(".hc-ok"), cancelar = q(".hc-cancelar");
    q(".hc-box").className = "hc-box" + (o.perigo ? " perigo" : "");
    q(".hc-ico").textContent = o.icone || "⚠";
    q(".hc-tit").textContent = o.titulo || "Confirmar";
    q(".hc-sub").textContent = o.sub || "";
    q(".hc-msg").textContent = o.mensagem || "";
    ok.textContent = o.textoOk || "Confirmar";
    return new Promise(resolve => {
      const fim = r => {
        ov.style.display = "none";
        ok.onclick = cancelar.onclick = ov.onclick = null;
        document.removeEventListener("keydown", tecla, true);
        resolve(r);
      };
      const tecla = e => {
        if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); fim(false); }
      };
      ok.onclick = () => fim(true);
      cancelar.onclick = () => fim(false);
      ov.onclick = e => { if (e.target === ov) fim(false); };
      document.addEventListener("keydown", tecla, true);
      ov.style.display = "flex";
      cancelar.focus();
    });
  };

  /* <form data-confirm="Excluir ...?"> : pede confirmacao no modal antes de enviar.
     O verbo do inicio da mensagem (Excluir, Rejeitar...) vira o texto do botao. */
  const VERBO = /^(Excluir|Rejeitar|Remover|Desativar|Apagar)\b/;
  window.hcConfirmarForms = function (raiz) {
    (raiz || document).querySelectorAll("form[data-confirm]").forEach(form => {
      form.addEventListener("submit", async e => {
        if (form.dataset.hcConfirmado) { delete form.dataset.hcConfirmado; return; }
        e.preventDefault();
        const msg = form.dataset.confirm;
        const verbo = (msg.match(VERBO) || [])[1];
        const ok = await window.hcConfirmar({
          titulo: "Confirmar", mensagem: msg, textoOk: verbo || "Confirmar",
          icone: verbo ? "🗑" : "⚠", perigo: true,
        });
        if (!ok) return;
        form.dataset.hcConfirmado = "1";
        if (form.requestSubmit) form.requestSubmit(e.submitter || undefined); else form.submit();
      });
    });
  };
})();
