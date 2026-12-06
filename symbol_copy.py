"""Shared stock-symbol copy controls for the web dashboards."""

from __future__ import annotations

import html


SYMBOL_COPY_CSS = """
.copy-symbol-control { display:inline-flex; align-items:center; gap:4px; }
.copy-symbol-button {
  display:inline-flex; align-items:center; justify-content:center;
  width:24px; height:24px; padding:4px; border:1px solid transparent;
  border-radius:5px; color:#758198; background:transparent; cursor:pointer;
}
.copy-symbol-button:hover { border-color:#d6d3f7; color:#5148b5; background:#f7f6ff; }
.copy-symbol-button:focus-visible { outline:2px solid #7569ed; outline-offset:2px; }
.copy-symbol-button svg {
  width:15px; height:15px; fill:none; stroke:currentColor; stroke-width:1.8;
  stroke-linecap:round; stroke-linejoin:round;
}
.copy-symbol-button.copied { color:#237a46; }
.copy-symbol-status {
  color:#237a46; font:600 10px/1 system-ui,sans-serif; white-space:nowrap;
}
.copy-symbol-status:empty { display:none; }
"""

SYMBOL_COPY_SCRIPT = """
<script>
(() => {
  async function copyStockSymbol(button) {
    const symbol = button.dataset.copySymbol;
    const status = button.nextElementSibling;
    try {
      if (window.isSecureContext && navigator.clipboard) {
        await navigator.clipboard.writeText(symbol);
      } else {
        const textarea = document.createElement("textarea");
        textarea.value = symbol;
        textarea.setAttribute("readonly", "");
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        document.body.appendChild(textarea);
        textarea.select();
        let copied = false;
        try {
          copied = document.execCommand("copy");
        } finally {
          textarea.remove();
          button.focus();
        }
        if (!copied) throw new Error("Clipboard copy was rejected.");
      }

      button.classList.add("copied");
      status.textContent = "Copied";
      window.setTimeout(() => {
        button.classList.remove("copied");
        status.textContent = "";
      }, 1200);
    } catch {
      button.classList.remove("copied");
      status.textContent = "Copy failed";
    }
  }

  document.addEventListener("click", event => {
    if (!(event.target instanceof Element)) return;
    const button = event.target.closest(".copy-symbol-button");
    if (button) void copyStockSymbol(button);
  });
})();
</script>
"""


def render_copy_button(
    symbol: str, *, label: str | None = None, text: str | None = None
) -> str:
    """Render an accessible copy button and its live feedback."""
    escaped_symbol = html.escape(symbol, quote=True)
    if not escaped_symbol:
        return ""
    button_label = label or f"Copy {symbol}"
    escaped_label = html.escape(button_label, quote=True)
    visible_text = f"<span>{html.escape(text)}</span>" if text else ""
    return (
        f"<button class='copy-symbol-button' type='button' "
        f"data-copy-symbol='{escaped_symbol}' title='{escaped_label}' "
        f"aria-label='{escaped_label}'>"
        "<svg aria-hidden='true' viewBox='0 0 24 24'>"
        "<rect x='9' y='9' width='12' height='12' rx='2'></rect>"
        "<path d='M15 9V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h4'>"
        f"</path></svg>{visible_text}</button>"
        "<span class='copy-symbol-status' aria-live='polite'></span>"
    )
