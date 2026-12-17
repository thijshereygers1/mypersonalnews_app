(() => {
  const paper = document.querySelector("[data-edition]");
  if (!paper) return;
  const selector = document.querySelector("#reader-language");
  const status = document.querySelector("#reader-status");
  const copy = document.querySelector("#edition-copy");
  const intro = copy.querySelector("[data-intro]");
  const articles = [...copy.querySelectorAll("[data-story]")];
  const originals = {
    intro: intro ? intro.textContent : "",
    stories: articles.map(article => ({
      key: article.dataset.story,
      ...Object.fromEntries([...article.querySelectorAll("[data-field]")]
        .map(field => [field.dataset.field, field.textContent]))
    }))
  };
  let language = "original";
  let busy = false;
  const expansions = new Map();
  const unavailableMessage = "Source text unavailable for this edition; use the source link.";
  paper.querySelectorAll("img").forEach(image => {
    const hide = () => { image.closest("figure").hidden = true; };
    image.addEventListener("error", hide);
    if (image.complete && !image.naturalWidth) hide();
  });

  async function request(kind, value, selectedLanguage) {
    const response = await fetch(`/reader/${paper.dataset.edition}/${kind}/${value}?language=${selectedLanguage}&version=${encodeURIComponent(paper.dataset.version)}`, {
      method: "POST",
      headers: { "Accept": "application/json" }
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.detail || "Reader request failed. Please try again.");
    return result;
  }

  function setBusy(value) {
    busy = value;
    selector.disabled = value;
    articles.forEach(article => {
      article.querySelector(".expand").disabled = value || article.dataset.sourceAvailable !== "true";
    });
  }

  selector.addEventListener("change", async () => {
    const selected = selector.value;
    setBusy(true);
    status.textContent = selected === "original" ? "" : "Translating articles…";
    try {
      const result = selected === "original" ? originals : await request("translate", selected, "original");
      if (intro) intro.textContent = result.intro;
      result.stories.forEach(story => {
        const article = articles.find(item => item.dataset.story === story.key);
        if (!article) return;
        article.querySelectorAll("[data-field]").forEach(field => {
          field.textContent = story[field.dataset.field];
        });
      });
      language = selected;
      if (language === "original") copy.removeAttribute("lang");
      else copy.lang = language;
      copy.dir = language === "ar" ? "rtl" : "ltr";
      articles.forEach(article => {
        article.querySelector(".expanded").hidden = true;
        const button = article.querySelector(".expand");
        button.textContent = "Expand";
        button.setAttribute("aria-expanded", "false");
        article.querySelector(".story-status").textContent =
          article.dataset.sourceAvailable === "true" ? "" : unavailableMessage;
      });
      status.textContent = selected === "original" ? "Original restored." : "AI translation displayed. Source links are unchanged.";
    } catch (error) {
      selector.value = language;
      status.textContent = error instanceof Error ? error.message : "Translation failed.";
    } finally {
      setBusy(false);
    }
  });

  articles.forEach(article => {
    const button = article.querySelector(".expand");
    const expanded = article.querySelector(".expanded");
    const message = article.querySelector(".story-status");
    button.addEventListener("click", async () => {
      if (busy) return;
      if (!expanded.hidden) {
        expanded.hidden = true;
        button.textContent = "Expand";
        button.setAttribute("aria-expanded", "false");
        return;
      }
      setBusy(true);
      message.textContent = "Loading saved source text…";
      const key = article.dataset.story;
      try {
        const result = expansions.get(key) || await request("expand", article.dataset.story, language);
        expansions.set(key, result);
        article.querySelector(".expanded-text").textContent = result.text;
        expanded.hidden = false;
        button.textContent = "Collapse";
        button.setAttribute("aria-expanded", "true");
        message.textContent = "";
      } catch (error) {
        message.textContent = error instanceof Error ? error.message : "Expansion failed.";
      } finally {
        setBusy(false);
      }
    });
  });
})();
