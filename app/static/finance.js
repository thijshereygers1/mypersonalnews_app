(() => {
  document.querySelectorAll(".market-chart").forEach(chart => {
    const select = chart.querySelector(".market-timeframe");
    const status = chart.querySelector(".market-status");
    const graph = chart.querySelector(".market-graph");
    const range = chart.querySelector(".market-range");
    let requestId = 0;
    async function load() {
      const current = ++requestId;
      status.textContent = "Loading prices…";
      graph.hidden = true;
      range.textContent = "";
      try {
        const query = new URLSearchParams({symbol: chart.dataset.symbol, timeframe: select.value});
        const response = await fetch(`/finance/history?${query}`);
        const result = await response.json();
        if (!response.ok) throw new Error(result.detail || "Price history unavailable.");
        if (current !== requestId) return;
        const points = result.prices;
        if (!points.length) throw new Error("No prices are available for this timeframe.");
        const values = points.map(point => point.close);
        const low = Math.min(...values), high = Math.max(...values);
        const span = high - low || 1;
        graph.querySelector("polyline").setAttribute("points", points.map((point, index) =>
          `${points.length === 1 ? 300 : 10 + 580 * index / (points.length - 1)},${170 - 160 * (point.close - low) / span}`
        ).join(" "));
        graph.querySelector(".market-single").toggleAttribute("hidden", points.length !== 1);
        graph.hidden = false;
        const first = points[0], last = points[points.length - 1];
        range.textContent = `${first.date}: ${first.close} · ${last.date}: ${last.close} · Range: ${low}–${high}`;
        status.textContent = "";
      } catch (error) {
        if (current === requestId) status.textContent = error instanceof Error ? error.message : "Price history unavailable.";
      }
    }
    select.addEventListener("change", load);
    load();
  });
})();
