import { dataHora } from "@/lib/format";
import type { TermoEstado } from "@/lib/tipos-alunos";

function esc(s: string | null | undefined) {
  return (s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]!);
}

export interface DadosImpressaoTermo {
  termo: TermoEstado;
  aluno: { nome: string; cpf?: string | null };
  /** identidade do estúdio (white-label): nome, logo e cor vêm do banco */
  estudio: { nome: string; logoSrc: string | null; cor: string | null };
  /** imagem da assinatura colhida na tela (objectURL), quando houver */
  assinaturaSrc: string | null;
}

const COR_PADRAO = "#7a2948";

function absoluta(url: string | null) {
  if (!url) return null;
  try {
    return new URL(url, window.location.href).href;
  } catch {
    return null;
  }
}

/** Bloco de assinatura: a assinatura colhida na tela, ou espaço para assinar no papel. */
function blocoAssinatura({ termo: t, aluno, assinaturaSrc }: DadosImpressaoTermo) {
  if (t.assinado) {
    return `
      <section class="assinatura">
        <div class="campo">
          <div class="traco">${assinaturaSrc ? `<img src="${esc(assinaturaSrc)}" alt="Assinatura">` : ""}</div>
          <p class="nome">${esc(t.assinatura_nome ?? aluno.nome)}</p>
          ${t.assinatura_documento ? `<p class="doc">CPF/Documento: ${esc(t.assinatura_documento)}</p>` : ""}
        </div>
        <p class="selo">✓ Assinado eletronicamente em ${esc(dataHora(t.assinado_em))}${t.assinatura_ip ? ` · IP ${esc(t.assinatura_ip)}` : ""}</p>
      </section>`;
  }
  return `
    <section class="assinatura">
      <p class="local">Local e data: <span class="em-branco"></span></p>
      <div class="campo">
        <div class="traco vazio"></div>
        <p class="nome">${esc(aluno.nome)}</p>
        <p class="doc">Assinatura do aluno ou responsável legal</p>
      </div>
    </section>`;
}

/** HTML completo do termo para impressão (função pura, sem DOM). */
export function montarHtmlTermo(d: DadosImpressaoTermo) {
  const { termo: t, aluno, estudio } = d;
  const cor = estudio.cor && /^#[0-9a-f]{6}$/i.test(estudio.cor) ? estudio.cor : COR_PADRAO;
  const logo = absoluta(estudio.logoSrc);
  const hoje = new Date().toLocaleDateString("pt-BR");
  const titulo = t.termo?.nome ?? "Termo de autorização de uso de imagem";

  return `<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<title>${esc(titulo)} - ${esc(aluno.nome)}</title>
<style>
  @page { size: A4; margin: 16mm 18mm 14mm; }
  * { box-sizing: border-box; }
  html { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  body { margin: 0; color: #1f2328; font: 11pt/1.65 Georgia, "Times New Roman", serif; }
  .sans { font-family: "Segoe UI", system-ui, -apple-system, Helvetica, Arial, sans-serif; }

  header { display: flex; align-items: center; gap: 14px; padding-bottom: 12px; border-bottom: 3px solid ${cor}; }
  header img { height: 52px; max-width: 160px; object-fit: contain; }
  header .estudio { font: 600 14pt/1.2 "Segoe UI", system-ui, sans-serif; color: ${cor}; letter-spacing: .2px; }
  header .sub { font: 8.5pt/1.3 "Segoe UI", system-ui, sans-serif; color: #6b7280; text-transform: uppercase; letter-spacing: 1.4px; margin-top: 2px; }

  h1 { margin: 26px 0 4px; text-align: center; font: 700 15pt/1.3 "Segoe UI", system-ui, sans-serif; color: #111827;
       text-transform: uppercase; letter-spacing: 1.6px; }
  .filete { width: 56px; height: 3px; background: ${cor}; margin: 10px auto 22px; border-radius: 2px; }

  .ficha { display: grid; grid-template-columns: 2.2fr 1fr 1fr; gap: 0; border: 1px solid #e5e7eb; border-radius: 10px;
           background: #fafafa; margin-bottom: 22px; overflow: hidden; }
  .ficha div { padding: 9px 14px; border-right: 1px solid #e5e7eb; }
  .ficha div:last-child { border-right: 0; }
  .ficha dt { font: 600 7.5pt/1.2 "Segoe UI", system-ui, sans-serif; color: #6b7280; text-transform: uppercase; letter-spacing: 1px; }
  .ficha dd { margin: 3px 0 0; font: 500 10.5pt/1.3 "Segoe UI", system-ui, sans-serif; color: #111827; }

  .termo { text-align: justify; hyphens: auto; }
  .termo p { margin: 0 0 10px; }
  .termo h1, .termo h2, .termo h3 { font-family: "Segoe UI", system-ui, sans-serif; color: #111827; text-transform: none; letter-spacing: 0;
       text-align: left; font-size: 11.5pt; margin: 18px 0 8px; }
  .termo ul, .termo ol { margin: 0 0 10px; padding-left: 22px; }
  .termo li { margin-bottom: 4px; }
  .termo strong, .termo b { color: #111827; }

  .assinatura { margin-top: 44px; break-inside: avoid; page-break-inside: avoid; }
  .assinatura .local { font-family: "Segoe UI", system-ui, sans-serif; font-size: 10pt; color: #374151; margin: 0 0 34px; }
  .em-branco { display: inline-block; width: 260px; border-bottom: 1px solid #9ca3af; transform: translateY(-3px); }
  .campo { width: 340px; margin: 0 auto; text-align: center; }
  .traco { height: 78px; border-bottom: 1.5px solid #111827; display: flex; align-items: flex-end; justify-content: center; }
  .traco img { max-height: 74px; max-width: 300px; object-fit: contain; margin-bottom: -4px; }
  .campo .nome { margin: 8px 0 0; font: 600 10.5pt/1.3 "Segoe UI", system-ui, sans-serif; color: #111827; }
  .campo .doc { margin: 2px 0 0; font: 9pt/1.3 "Segoe UI", system-ui, sans-serif; color: #6b7280; }
  .selo { margin: 18px auto 0; width: fit-content; padding: 5px 12px; border-radius: 999px; font: 8.5pt/1.3 "Segoe UI", system-ui, sans-serif;
          color: #166534; background: #ecfdf3; border: 1px solid #bbf7d0; }

  footer { position: fixed; bottom: 0; left: 0; right: 0; display: flex; justify-content: space-between;
           font: 8pt/1.2 "Segoe UI", system-ui, sans-serif; color: #9ca3af; border-top: 1px solid #e5e7eb; padding-top: 6px; }
</style></head><body>
<header>
  ${logo ? `<img src="${esc(logo)}" alt="">` : ""}
  <div><div class="estudio">${esc(estudio.nome)}</div><div class="sub">Autorização de uso de imagem</div></div>
</header>

<h1>${esc(titulo)}</h1>
<div class="filete"></div>

<dl class="ficha">
  <div><dt>Aluno(a)</dt><dd>${esc(aluno.nome)}</dd></div>
  <div><dt>CPF</dt><dd>${esc(aluno.cpf || "—")}</dd></div>
  <div><dt>Emitido em</dt><dd>${hoje}</dd></div>
</dl>

<main class="termo">${t.texto_html ?? ""}</main>

${blocoAssinatura(d)}

<footer><span>${esc(estudio.nome)}</span><span>${esc(titulo)} · ${esc(aluno.nome)}</span></footer>
</body></html>`;
}

/**
 * Imprime o termo de uso de imagem do aluno (texto já preenchido pelo servidor) pela janela de impressão do
 * navegador, que também salva em PDF. Usa um iframe isolado: sem `allow-scripts`, nada do HTML do termo executa.
 */
export function imprimirTermo(d: DadosImpressaoTermo) {
  const html = montarHtmlTermo(d);

  const frame = document.createElement("iframe");
  frame.setAttribute("sandbox", "allow-same-origin allow-modals");
  frame.setAttribute("aria-hidden", "true");
  frame.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0;visibility:hidden";
  frame.srcdoc = html;
  frame.onload = () => {
    const w = frame.contentWindow;
    const doc = frame.contentDocument;
    if (!w || !doc) return;
    let feito = false;
    const imprimir = () => {
      if (feito) return;
      feito = true;
      w.focus();
      w.print();
      setTimeout(() => frame.remove(), 1000);
    };
    // espera logo e assinatura carregarem (no máximo 3 s) antes de abrir a impressão
    const pendentes = Array.from(doc.images).filter((i) => !i.complete);
    if (!pendentes.length) return imprimir();
    let faltam = pendentes.length;
    const uma = () => (--faltam <= 0 ? imprimir() : undefined);
    pendentes.forEach((i) => {
      i.onload = uma;
      i.onerror = uma;
    });
    setTimeout(imprimir, 3000);
  };
  document.body.appendChild(frame);
}
