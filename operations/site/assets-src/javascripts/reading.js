// Keep the homepage search keyboard accessible using Material's existing search.
document.addEventListener("click", (event) => {
  if (!event.target.closest("[data-knowledge-search]")) return;
  const toggle = document.getElementById("__search");
  const input = document.querySelector('[data-md-component="search-query"]');
  if (!toggle || !input) return;
  event.preventDefault();
  toggle.checked = true;
  toggle.dispatchEvent(new Event("change", { bubbles: true }));
  input.focus();
});

// Publication times omit their offset; state the shared display timezone once in the footer.
const displayTimezone = window.OPERATIONS_JOURNAL_DISPLAY?.timezone;
const copyright = document.querySelector(".md-copyright__highlight");
if (displayTimezone && copyright) {
  copyright.append(` · 時間以 ${displayTimezone} 顯示`);
}
