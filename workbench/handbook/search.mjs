// Article, sidebar and heading links work without JavaScript. Download the index on the first search.

const languageLinks = document.querySelectorAll('header nav a[lang]');
function syncLanguageLinks() {
  const section = Array.from(document.querySelectorAll('.outline a')).find(a => a.hash === location.hash);
  for (const link of languageLinks) {
    link.hash = link.lang === document.documentElement.lang ? location.hash : section?.dataset.translation || '';
  }
}
syncLanguageLinks();
window.addEventListener('hashchange', syncLanguageLinks);

const input=document.getElementById('search');
const output=document.getElementById('results');
const topics=document.getElementById('topics');
let render;
input.addEventListener('input', async () => {
  const text = input.value.trim();
  topics.hidden = Boolean(text);
  if (render) return render(text);
  output.textContent = text ? output.dataset.pending : '';
  if (!text) return;
  try {
    const { publicSearch } = await import('../src/handbookSearch.tsx');
    if (render || !input.value.trim()) return;
    render = publicSearch(output);
    render(input.value.trim());
  } catch {
    if (input.value.trim()) output.textContent = output.dataset.error;
  }
});
