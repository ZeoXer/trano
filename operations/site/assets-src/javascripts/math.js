// Render the formulas marked up by pymdownx.arithmatex. KaTeX is self-hosted and
// loaded only on pages that contain math.
(() => {
  const base = new URL("katex/", document.currentScript.src);
  const start = () => {
    const formulas = document.querySelectorAll(".arithmatex");
    if (!formulas.length) return;
    const style = document.createElement("link");
    style.rel = "stylesheet";
    style.href = new URL("katex.min.css", base);
    const script = document.createElement("script");
    script.src = new URL("katex.min.js", base);
    script.onload = () => formulas.forEach((element) => {
      // Generic mode wraps formulas as \(…\) or \[…\].
      const text = element.textContent.trim();
      window.katex.render(text.slice(2, -2), element, {
        displayMode: text.startsWith("\\["),
        throwOnError: false,
      });
    });
    document.head.append(style, script);
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
