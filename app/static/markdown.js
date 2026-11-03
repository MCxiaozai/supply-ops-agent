"use strict";

// 安全转义 HTML，模型输出始终作为文本处理。
function escapeAgentHtml(value) {
  return String(value).replace(/[&<>"']/g, (char) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[char]);
}

// 将受支持的 Markdown 子集渲染成页面内容，并在流式期间隐藏未完成的图表块。
function renderAgentMarkdown(container, source, final = false) {
  const lines = translateAgentBusinessTerms(source).split("\n").flatMap(splitInlineOrderedList);
  const html = [];
  const lineCharts = [];
  let paragraph = [];
  let currentHeading = "";
  const flushParagraph = () => {
    if (!paragraph.length) return;
    html.push(`<p>${inlineAgentMarkdown(paragraph.join(" "))}</p>`);
    paragraph = [];
  };
  for (let i = 0; i < lines.length;) {
    const line = lines[i];
    const chartStart = line.match(/^\s*```chart\s*$/i);
    if (chartStart) {
      flushParagraph();
      const body = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) body.push(lines[i++]);
      const closed = i < lines.length;
      if (closed) i++;
      if (!closed && !final) continue;
      try {
        const chart = JSON.parse(body.join("\n"));
        const lineIndex = chart?.type === "line" ? lineCharts.push(chart) - 1 : -1;
        const card = renderAgentChart(chart, lineIndex);
        if (card) html.push(card);
        else html.push('<p class="chart-error">图表数据不完整，暂时无法绘制。</p>');
      } catch {
        if (final) html.push(`<pre><code>${escapeAgentHtml(body.join("\n"))}</code></pre>`);
      }
      continue;
    }
    if (/^\s*```/.test(line)) {
      flushParagraph();
      const code = [];
      i++;
      while (i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i++]);
      if (i < lines.length) i++;
      if (i >= lines.length && !final) continue;
      const sourceCode = code.join("\n");
      let chartCard = "";
      try {
        // 兼容模型误用普通 JSON 代码块输出标准图表数据的情况。
        const chart = JSON.parse(sourceCode);
        const lineIndex = chart?.type === "line" ? lineCharts.push(chart) - 1 : -1;
        chartCard = renderAgentChart(chart, lineIndex);
      } catch {
        // 普通代码块不是 JSON 时继续按代码展示。
      }
      html.push(chartCard || `<pre><code>${escapeAgentHtml(sourceCode)}</code></pre>`);
      continue;
    }
    if (i + 1 < lines.length && line.includes("|") && /^\s*\|?\s*:?-{3,}/.test(lines[i + 1])) {
      flushParagraph();
      const headers = splitAgentTable(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].includes("|")) rows.push(splitAgentTable(lines[i++]));
      const cells = (row, tag, rowClass = "") => `<tr${rowClass ? ` class="${rowClass}"` : ""}>${row.map((cell) => `<${tag}>${inlineAgentMarkdown(cell, tag === "td")}</${tag}>`).join("")}</tr>`;
      const coloredRows = rows.map((row) => {
        const severity = agentTableRowSeverity(headers, row);
        return cells(row, "td", severity ? `severity-row-${severity}` : "");
      }).join("");
      html.push(`<div class="md-table-block"><div class="md-table-wrap"><table><thead>${cells(headers, "th")}</thead><tbody>${coloredRows}</tbody></table></div><button class="md-table-expand" type="button">放大查看</button></div>`);
      const rankingChart = buildSalesRankingChart(currentHeading, headers, rows);
      if (rankingChart) html.push(renderAgentChart(rankingChart));
      continue;
    }
    if (/^\s*---+\s*$/.test(line)) { flushParagraph(); html.push("<hr>"); i++; continue; }
    if (/^\s{0,3}#{1,3}\s/.test(line)) { flushParagraph(); const n = (line.match(/^\s*(#+)/) || ["", "#"])[1].length; currentHeading = line.replace(/^\s*#{1,3}\s+/, ""); html.push(`<h${n}>${inlineAgentMarkdown(currentHeading)}</h${n}>`); i++; continue; }
    if (/^\s*\d+[.)]\s+/.test(line)) {
      flushParagraph(); const items = [];
      while (i < lines.length && /^\s*\d+[.)]\s+/.test(lines[i])) items.push(`<li>${inlineAgentMarkdown(lines[i++].replace(/^\s*\d+[.)]\s+/, ""))}</li>`);
      html.push(`<ol>${items.join("")}</ol>`); continue;
    }
    if (/^\s*[-*]\s+/.test(line)) {
      flushParagraph(); const items = [];
      while (i < lines.length && /^\s*[-*]\s+/.test(lines[i])) items.push(`<li>${inlineAgentMarkdown(lines[i++].replace(/^\s*[-*]\s+/, ""))}</li>`);
      html.push(`<ul>${items.join("")}</ul>`); continue;
    }
    if (!line.trim()) { flushParagraph(); i++; continue; }
    paragraph.push(line.trim()); i++;
  }
  flushParagraph();
  container.innerHTML = html.join("");
  decorateAgentTables(container);
  decorateAgentLineCharts(container, lineCharts);
}

// 从状态文字或可用量与警戒线推导告警等级，保证分组表也能正确着色。
function agentTableRowSeverity(headers, row) {
  const text = row.join(" ");
  if (/告急|无可用库存|已缺货|已断货|缺货/.test(text)) return "urgent";
  if (/需关注|预警/.test(text)) return "warning";

  const availableIndex = headers.findIndex((header) => /可用库存|可用/.test(header));
  const safetyIndex = headers.findIndex((header) => /警戒线|安全库存/.test(header));
  if (availableIndex < 0 || safetyIndex < 0) return "";
  const readNumber = (value) => {
    const match = String(value || "").replace(/,/g, "").match(/-?\d+(?:\.\d+)?/);
    return match ? Number(match[0]) : null;
  };
  const available = readNumber(row[availableIndex]);
  const safetyStock = readNumber(row[safetyIndex]);
  if (available === null || safetyStock === null) return "";
  if (available <= safetyStock) return "urgent";
  if (available <= safetyStock * 1.5) return "warning";
  return "";
}

// 兼容模型把多个编号事项挤在同一行的回答，将连续编号拆成独立列表项。
function splitInlineOrderedList(line) {
  const markers = [...line.matchAll(/(?:^|\s)(\d+)[.)]\s+/g)].map((match) => ({
    number: Number(match[1]),
    start: match.index + match[0].indexOf(match[1]),
  }));
  if (markers.length < 2 || markers[0].number !== 1) return [line];
  if (!markers.every((marker, index) => marker.number === index + 1)) return [line];
  return markers.map((marker, index) => line.slice(marker.start, markers[index + 1]?.start).trim());
}

// 把 Agent 输出里的常见业务枚举翻译成中文，接口内部仍保留稳定的英文值。
function translateAgentBusinessTerms(source) {
  const labels = {
    partially_refunded: "部分退款", pending: "待付款", paid: "已付款",
    shipped: "已发货", completed: "已完成", refunded: "已退款", cancelled: "已取消",
  };
  return String(source || "").replace(/\b(partially_refunded|pending|paid|shipped|completed|refunded|cancelled)\b/g, (value) => labels[value] || value);
}

// 热销商品排行表同时生成横向条形图；限制展示前十项，保留完整表格供细看。
function buildSalesRankingChart(heading, headers, rows) {
  if (!/热销商品|销量排行|销售排行|按销量/.test(heading) || !rows.length) return null;
  const quantityIndex = headers.findIndex((header) => /销量|销售数量|件数|售出数量/.test(header));
  if (quantityIndex < 0) return null;
  const skuIndex = headers.findIndex((header) => /SKU/i.test(header));
  const nameIndex = headers.findIndex((header) => /商品名称|产品名称|商品|产品/.test(header));
  const ranked = rows.map((row) => {
    const rawValue = row[quantityIndex] || "";
    const numberText = rawValue.replace(/,/g, "").match(/-?\d+(?:\.\d+)?/);
    const sku = skuIndex >= 0 ? (row[skuIndex] || "").replace(/[*`]/g, "").trim() : "";
    const name = nameIndex >= 0 ? (row[nameIndex] || "").replace(/[*`]/g, "").trim() : "";
    return { label: [sku, name].filter(Boolean).join(" · ") || name || sku, value: numberText ? Number(numberText[0]) : NaN };
  }).filter((item) => item.label && Number.isFinite(item.value));
  if (!ranked.length) return null;
  ranked.sort((left, right) => right.value - left.value);
  const top = ranked.slice(0, 10);
  return { type: "rank", title: "热销商品销量排行", unit: "件", labels: top.map((item) => item.label), values: top.map((item) => item.value) };
}

// 为每个表格显示放大入口，避免响应式布局或流式重绘导致尺寸检测漏判。
function decorateAgentTables(container) {
  container.querySelectorAll(".md-table-block").forEach((block) => {
    const wrap = block.querySelector(".md-table-wrap");
    const button = block.querySelector(".md-table-expand");
    if (!wrap || !button) return;
    button.hidden = false;
    button.onclick = () => openAgentTableModal(wrap.querySelector("table"));
  });
}

// 在独立的大尺寸弹窗中展示完整表格，不改变聊天气泡本身的排版。
function openAgentTableModal(table) {
  if (!table) return;
  const modal = document.getElementById("table-modal");
  const content = document.getElementById("table-modal-content");
  if (!modal || !content) return;
  content.replaceChildren(table.cloneNode(true));
  modal.hidden = false;
  document.body.classList.add("modal-open");
  document.getElementById("table-modal-close")?.focus();
}

function closeAgentTableModal() {
  const modal = document.getElementById("table-modal");
  if (!modal || modal.hidden) return;
  modal.hidden = true;
  document.getElementById("table-modal-content")?.replaceChildren();
  document.body.classList.remove("modal-open");
}

document.addEventListener("click", (event) => {
  if (event.target.closest("#table-modal-close") || event.target.id === "table-modal") closeAgentTableModal();
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") closeAgentTableModal();
});

// 仅支持常用安全行内格式。
function inlineAgentMarkdown(value, emphasizeSeverity = false) {
  let escaped = escapeAgentHtml(value);
  escaped = escaped.replace(/`([^`]+)`/g, "<code>$1</code>");
  escaped = escaped.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>");
  escaped = escaped.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  if (emphasizeSeverity) {
    escaped = escaped.replace(/告急|无可用库存|已缺货|已断货|缺货/g, (label) => `<span class="severity-badge severity-urgent">${label}</span>`);
    escaped = escaped.replace(/需关注|预警/g, (label) => `<span class="severity-badge severity-warning">${label}</span>`);
  }
  return escaped;
}

function splitAgentTable(line) {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((cell) => cell.trim());
}

// 图表使用本地 SVG/CSS 绘制，不依赖外部图表 CDN。
function renderAgentChart(chart, lineIndex = -1) {
  const types = ["line", "bar", "rank", "pie"];
  const multiLine = chart?.type === "line" && Array.isArray(chart.series);
  const multiBar = chart?.type === "bar" && Array.isArray(chart.series);
  if (!chart || !types.includes(chart.type) || !Array.isArray(chart.labels) || !chart.labels.length || chart.labels.length > 20) return "";
  if (multiLine) {
    // 折线序列末尾缺少值时补 null，仅表示缺失数据，不推测或生成价格。
    chart.series.forEach((series) => {
      if (Array.isArray(series.values) && series.values.length < chart.labels.length) {
        series.values = [...series.values, ...Array(chart.labels.length - series.values.length).fill(null)];
      }
    });
  }
  if (multiLine || multiBar) {
    if (!chart.series.length || chart.series.length > 6 || chart.series.some((series) =>
      !Array.isArray(series.values) || series.values.length !== chart.labels.length ||
      series.values.some((value) => value !== null && !Number.isFinite(Number(value))) ||
      (series.bridge_from && (
        !Number.isInteger(series.bridge_from.index) || series.bridge_from.index < 0 ||
        series.bridge_from.index >= chart.labels.length || !Number.isFinite(Number(series.bridge_from.value))
      ))
    )) return "";
    if (!chart.series.some((series) => series.values.some((value) => value !== null))) return "";
  } else if (!Array.isArray(chart.values) || chart.labels.length !== chart.values.length) {
    return "";
  }
  const values = multiLine || multiBar ? [] : chart.values.map((value) => chart.type === "line" && value === null ? null : Number(value));
  if (!multiLine && !multiBar && chart.type === "line") {
    if (values.some((value) => value !== null && !Number.isFinite(value)) || values.every((value) => value === null)) return "";
  } else if (!multiLine && values.some((value) => !Number.isFinite(value))) {
    return "";
  }
  const title = chart.title || chart.unit
    ? `<div class="chart-title">${escapeAgentHtml(chart.title || "数据图表")}${chart.unit ? `<span class="chart-unit">单位：${escapeAgentHtml(chart.unit)}</span>` : ""}</div>`
    : "";
  if (chart.type === "pie") {
    const sum = values.reduce((a, b) => a + Math.max(0, b), 0);
    if (!sum) return "";
    let acc = 0;
    const stops = values.map((value, i) => { const start = acc; acc += Math.max(0, value) / sum * 100; return `var(--chart-${i % 6}) ${start}% ${acc}%`; }).join(",");
    const legend = chart.labels.map((label, i) => `<div class="chart-legend"><i style="background:var(--chart-${i % 6})"></i>${escapeAgentHtml(label)}<b>${values[i]}</b></div>`).join("");
    return `<section class="chart-card">${title}<div class="chart-pie-layout"><div class="chart-pie" style="background:conic-gradient(${stops})"></div><div>${legend}</div></div></section>`;
  }
  if (chart.type === "rank") {
    const max = Math.max(...values, 1);
    if (/采购报价|供应商报价|报价比较/.test(chart.title || "")) {
      const min = Math.min(...values);
      const range = Math.max(...values) - min;
      // 报价越高柱条越长，映射范围明确显示为本次最低至最高报价，避免方向与读图直觉相反。
      return `<section class="chart-card">${title}<p class="rank-quote-note">柱条越长表示报价越高；长度按本次报价区间映射，横条起点一致。</p>${chart.labels.map((label, i) => {
        const difference = Math.max(0, values[i] - min);
        const width = range === 0 ? 100 : 18 + (difference / range) * 82;
        const delta = difference === 0 ? "最低" : `高 ¥${formatChartNumber(difference)}`;
        return `<div class="rank-item rank-quote-item"><span>${escapeAgentHtml(label)}</span><div><i style="width:${width}%"></i></div><b>¥${formatChartNumber(values[i])}<small>${delta}</small></b></div>`;
      }).join("")}<div class="rank-quote-scale"><span>最低 ¥${formatChartNumber(min)}</span><span>最高 ¥${formatChartNumber(Math.max(...values))}</span></div></section>`;
    }
    return `<section class="chart-card">${title}${chart.labels.map((label, i) => `<div class="rank-item"><span>${escapeAgentHtml(label)}</span><div><i style="width:${Math.max(0, values[i] / max * 100)}%"></i></div><b>${values[i]}</b></div>`).join("")}</section>`;
  }
  if (chart.type === "bar") {
    if (multiBar) {
      // 多序列柱状图按类别分组横向排列，标签长时仍能清楚比较数值。
      const max = Math.max(1, ...chart.series.flatMap((series) => series.values.map(Number)));
      const legend = chart.series.map((series, index) =>
        `<span class="chart-line-legend-item"><i style="--series-color:var(--chart-${Math.max(0, Math.min(5, Number(series.color ?? index) || 0))})"></i>${escapeAgentHtml(series.name || "数据")}</span>`
      ).join("");
      const rows = chart.labels.map((label, labelIndex) => {
        const bars = chart.series.map((series, seriesIndex) => {
          const value = Number(series.values[labelIndex]);
          const colorIndex = Math.max(0, Math.min(5, Number(series.color ?? seriesIndex) || 0));
          return `<div class="multi-bar-series"><span>${escapeAgentHtml(series.name || "数据")}</span><div class="multi-bar-track"><i style="width:${Math.max(0, value / max * 100)}%;--series-color:var(--chart-${colorIndex})"></i></div><b>${formatChartNumber(value)}</b></div>`;
        }).join("");
        return `<div class="multi-bar-row"><strong title="${escapeAgentHtml(label)}">${escapeAgentHtml(label)}</strong><div class="multi-bar-values">${bars}</div></div>`;
      }).join("");
      return `<section class="chart-card">${title}<div class="chart-line-legend">${legend}</div><div class="multi-bar-chart">${rows}</div></section>`;
    }
    const max = Math.max(...values, 1);
    return `<section class="chart-card">${title}<div class="bar-chart">${chart.labels.map((label, i) => `<div class="bar-column"><b>${values[i]}</b><i style="height:${Math.max(0, values[i] / max * 100)}%"></i><span>${escapeAgentHtml(label)}</span></div>`).join("")}</div></section>`;
  }
  if (multiLine) {
    const legend = chart.series.map((series) =>
      `<span class="chart-line-legend-item"><i style="--series-color:var(--chart-${Math.max(0, Math.min(5, Number(series.color) || 0))})"></i>${escapeAgentHtml(series.name || "数据")}</span>`
    ).join("");
    return `<section class="chart-card">${title}<div class="chart-line-legend">${legend}</div><div class="chart-line-wrap" data-line-chart="${lineIndex}">${renderAgentMultiLineSvg(chart)}</div></section>`;
  }
  return `<section class="chart-card">${title}<div class="chart-line-wrap" data-line-chart="${lineIndex}">${renderAgentLineSvg(chart, values)}</div></section>`;
}

// 多序列折线跨过缺失日期连接有效点，并可用不同颜色区分实际值和预测值。
function renderAgentMultiLineSvg(chart) {
  const width = 640;
  const height = 220;
  const padding = { top: 14, right: 14, bottom: 30, left: 56 };
  const allValues = chart.series.flatMap((series) => series.values.map((value) => value === null ? null : Number(value)).filter((value) => value !== null));
  const rawMax = Math.max(...allValues);
  const rawMin = Math.min(...allValues);
  const margin = (rawMax - rawMin) * 0.18 || Math.max(1, Math.abs(rawMax) * 0.04);
  const max = rawMax + margin;
  const min = Math.max(0, rawMin - margin);
  const span = max - min || 1;
  const innerWidth = width - padding.left - padding.right;
  const innerHeight = height - padding.top - padding.bottom;
  const x = (index) => padding.left + (chart.labels.length === 1 ? innerWidth / 2 : index / (chart.labels.length - 1) * innerWidth);
  const y = (value) => padding.top + innerHeight - (value - min) / span * innerHeight;
  const axes = [];
  for (let index = 0; index <= 3; index += 1) {
    const value = max - span / 3 * index;
    const yPosition = y(value);
    axes.push(`<line x1="${padding.left}" y1="${yPosition}" x2="${width - padding.right}" y2="${yPosition}" class="chart-grid-line"/>`);
    axes.push(`<text x="${padding.left - 8}" y="${yPosition + 3}" text-anchor="end" class="chart-axis-label">${escapeAgentHtml(formatChartNumber(value))}</text>`);
  }
  const plots = chart.series.map((series) => {
    const colorIndex = Math.max(0, Math.min(5, Number(series.color) || 0));
    const paths = [];
    let segment = [];
    if (series.bridge_from) {
      segment.push({ index: series.bridge_from.index, value: Number(series.bridge_from.value) });
    }
    series.values.forEach((rawValue, index) => {
      if (rawValue === null) return;
      segment.push({ index, value: Number(rawValue) });
    });
    if (segment.length) paths.push(segment);
    const lines = paths.map((points) => {
      const d = points.map((point, index) => `${index ? "L" : "M"}${x(point.index).toFixed(1)},${y(point.value).toFixed(1)}`).join(" ");
      return `<path d="${d}" class="chart-line-path chart-multi-line" style="--series-color:var(--chart-${colorIndex})" ${series.dashed ? 'stroke-dasharray="5 4"' : ""}/>`;
    }).join("");
    const dots = series.values.map((rawValue, index) => {
      if (rawValue === null) return "";
      const value = Number(rawValue);
      return `<circle cx="${x(index)}" cy="${y(value)}" r="2.7" class="chart-multi-dot" style="--series-color:var(--chart-${colorIndex})"><title>${escapeAgentHtml(series.name || "数据")} · ${escapeAgentHtml(chart.labels[index])}：${escapeAgentHtml(value)}</title></circle>`;
    }).join("");
    return `${lines}${dots}`;
  }).join("");
  const labelStep = Math.max(1, Math.ceil(chart.labels.length / 9));
  const labels = chart.labels.map((label, index) => {
    const todayIndex = chart.labels.findIndex((item) => item === "今天" || item === "0");
    if (index % labelStep !== 0 && index !== todayIndex && index !== chart.labels.length - 1) return "";
    return `<text x="${x(index)}" y="${height - 7}" text-anchor="middle" class="chart-axis-label">${escapeAgentHtml(label)}</text>`;
  }).join("");
  return `<svg class="line-chart" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-label="${escapeAgentHtml(chart.title || "折线图")}">
    ${axes.join("")}${plots}${labels}
    <rect x="${padding.left}" y="${padding.top}" width="${innerWidth}" height="${innerHeight}" class="chart-hover-capture"/>
    <line x1="0" x2="0" y1="${padding.top}" y2="${height - padding.bottom}" class="chart-hover-guide" opacity="0"/>
    <circle cx="0" cy="0" r="4" class="chart-hover-dot" opacity="0"/>
  </svg><div class="chart-tooltip" hidden></div>`;
}

// 用带坐标轴和悬停元素的 SVG 绘制折线图，保持缩放清晰并支持长标签抽样。
function renderAgentLineSvg(chart, values) {
  const width = 640;
  const height = 220;
  const padding = { top: 14, right: 14, bottom: 30, left: 56 };
  const validPoints = values
    .map((value, index) => value === null ? null : { value, index })
    .filter((point) => point !== null);
  const observedValues = validPoints.map((point) => point.value);
  const rawMax = Math.max(...observedValues);
  const rawMin = Math.min(...observedValues);
  const margin = (rawMax - rawMin) * 0.18 || Math.max(1, Math.abs(rawMax) * 0.04);
  const max = rawMax + margin;
  const min = Math.max(0, rawMin - margin);
  const span = max - min || 1;
  const innerWidth = width - padding.left - padding.right;
  const innerHeight = height - padding.top - padding.bottom;
  const x = (index) => padding.left + (chart.labels.length === 1 ? innerWidth / 2 : index / (chart.labels.length - 1) * innerWidth);
  const y = (value) => padding.top + innerHeight - (value - min) / span * innerHeight;
  const gradientId = `chart-area-${Math.random().toString(36).slice(2)}`;
  const axes = [];
  for (let index = 0; index <= 3; index += 1) {
    const value = max - span / 3 * index;
    const yPosition = y(value);
    axes.push(`<line x1="${padding.left}" y1="${yPosition}" x2="${width - padding.right}" y2="${yPosition}" class="chart-grid-line"/>`);
    axes.push(`<text x="${padding.left - 8}" y="${yPosition + 3}" text-anchor="end" class="chart-axis-label">${escapeAgentHtml(formatChartNumber(value))}</text>`);
  }
  const linePath = validPoints.map((point, index) => `${index ? "L" : "M"}${x(point.index).toFixed(1)},${y(point.value).toFixed(1)}`).join(" ");
  const firstPoint = validPoints[0];
  const lastPoint = validPoints[validPoints.length - 1];
  const areaPath = validPoints.length > 1
    ? `${linePath} L${x(lastPoint.index).toFixed(1)},${y(min).toFixed(1)} L${x(firstPoint.index).toFixed(1)},${y(min).toFixed(1)} Z`
    : "";
  const dots = validPoints.map((point) => `<circle cx="${x(point.index)}" cy="${y(point.value)}" r="2.7" class="chart-line-dot"><title>${escapeAgentHtml(chart.labels[point.index])}：${escapeAgentHtml(point.value)}</title></circle>`).join("");
  const labelStep = Math.max(1, Math.ceil(chart.labels.length / 7));
  const labels = chart.labels.map((label, index) => {
    if (index % labelStep !== 0 && index !== chart.labels.length - 1) return "";
    return `<text x="${x(index)}" y="${height - 7}" text-anchor="middle" class="chart-axis-label">${escapeAgentHtml(label)}</text>`;
  }).join("");
  return `<svg class="line-chart" viewBox="0 0 ${width} ${height}" preserveAspectRatio="none" aria-label="${escapeAgentHtml(chart.title || "折线图")}">
    <defs><linearGradient id="${gradientId}" x1="0" y1="0" x2="0" y2="1"><stop offset="0%" stop-color="var(--chart-accent)" stop-opacity=".2"/><stop offset="100%" stop-color="var(--chart-accent)" stop-opacity="0"/></linearGradient></defs>
    ${axes.join("")}<path d="${areaPath}" fill="url(#${gradientId})"/><path d="${linePath}" class="chart-line-path"/>${dots}${labels}
    <rect x="${padding.left}" y="${padding.top}" width="${innerWidth}" height="${innerHeight}" class="chart-hover-capture"/>
    <line x1="0" x2="0" y1="${padding.top}" y2="${height - padding.bottom}" class="chart-hover-guide" opacity="0"/>
    <circle cx="0" cy="0" r="4" class="chart-hover-dot" opacity="0"/>
  </svg><div class="chart-tooltip" hidden></div>`;
}

// 将悬停位置映射到最近的数据点，并显示其精确日期与数值。
function decorateAgentLineCharts(container, charts) {
  container.querySelectorAll("[data-line-chart]").forEach((wrapper) => {
    const chart = charts[Number(wrapper.dataset.lineChart)];
    const svg = wrapper.querySelector("svg");
    const capture = wrapper.querySelector(".chart-hover-capture");
    const guide = wrapper.querySelector(".chart-hover-guide");
    const focusDot = wrapper.querySelector(".chart-hover-dot");
    const tooltip = wrapper.querySelector(".chart-tooltip");
    if (!chart || !svg || !capture || !guide || !focusDot || !tooltip) return;
    if (Array.isArray(chart.series)) {
      decorateAgentMultiLineChart(chart, svg, capture, guide, focusDot, tooltip);
      return;
    }
    const values = chart.values.map((value) => value === null ? null : Number(value));
    const observedValues = values.filter((value) => value !== null);
    const padding = { left: 56, right: 14, top: 14, bottom: 30 };
    const innerWidth = 640 - padding.left - padding.right;
    const rawMax = Math.max(...observedValues);
    const rawMin = Math.min(...observedValues);
    const margin = (rawMax - rawMin) * 0.18 || Math.max(1, Math.abs(rawMax) * 0.04);
    const max = rawMax + margin;
    const min = Math.max(0, rawMin - margin);
    const span = max - min || 1;
    const innerHeight = 220 - padding.top - padding.bottom;
    const x = (index) => padding.left + (values.length === 1 ? innerWidth / 2 : index / (values.length - 1) * innerWidth);
    const y = (value) => padding.top + innerHeight - (value - min) / span * innerHeight;
    capture.addEventListener("mousemove", (event) => {
      const bounds = svg.getBoundingClientRect();
      if (!bounds.width) return;
      const svgX = (event.clientX - bounds.left) / bounds.width * 640;
      const index = Math.max(0, Math.min(values.length - 1, Math.round((svgX - padding.left) / innerWidth * (values.length - 1))));
      const pointX = x(index);
      guide.setAttribute("x1", pointX);
      guide.setAttribute("x2", pointX);
      guide.setAttribute("opacity", "1");
      const hasValue = values[index] !== null;
      const pointY = hasValue ? y(values[index]) : padding.top;
      focusDot.setAttribute("cx", pointX);
      focusDot.setAttribute("cy", pointY);
      focusDot.setAttribute("opacity", hasValue ? "1" : "0");
      tooltip.replaceChildren();
      const label = document.createElement("span");
      label.textContent = String(chart.labels[index]);
      const value = document.createElement("strong");
      value.textContent = hasValue
        ? `${Number(values[index]).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}${chart.unit ? ` ${chart.unit}` : ""}`
        : "该日期无记录，折线连接相邻有数据日期";
      tooltip.append(label, value);
      tooltip.hidden = false;
      tooltip.style.left = `${Math.max(48, Math.min(bounds.width - 48, pointX / 640 * bounds.width))}px`;
      tooltip.style.top = `${Math.max(8, pointY / 220 * bounds.height - 8)}px`;
    });
    capture.addEventListener("mouseleave", () => {
      guide.setAttribute("opacity", "0");
      focusDot.setAttribute("opacity", "0");
      tooltip.hidden = true;
    });
  });
}

// 多条折线悬停时显示同一日期可用的全部真实值和预测值。
function decorateAgentMultiLineChart(chart, svg, capture, guide, focusDot, tooltip) {
  const allValues = chart.series.flatMap((series) => series.values.map((value) => value === null ? null : Number(value)).filter((value) => value !== null));
  if (!allValues.length) return;
  const padding = { left: 56, right: 14, top: 14, bottom: 30 };
  const innerWidth = 640 - padding.left - padding.right;
  const rawMax = Math.max(...allValues);
  const rawMin = Math.min(...allValues);
  const margin = (rawMax - rawMin) * 0.18 || Math.max(1, Math.abs(rawMax) * 0.04);
  const max = rawMax + margin;
  const min = Math.max(0, rawMin - margin);
  const span = max - min || 1;
  const innerHeight = 220 - padding.top - padding.bottom;
  const x = (index) => padding.left + (chart.labels.length === 1 ? innerWidth / 2 : index / (chart.labels.length - 1) * innerWidth);
  const y = (value) => padding.top + innerHeight - (value - min) / span * innerHeight;
  capture.addEventListener("mousemove", (event) => {
    const bounds = svg.getBoundingClientRect();
    if (!bounds.width) return;
    const svgX = (event.clientX - bounds.left) / bounds.width * 640;
    const index = Math.max(0, Math.min(chart.labels.length - 1, Math.round((svgX - padding.left) / innerWidth * (chart.labels.length - 1))));
    const pointX = x(index);
    const rows = chart.series
      .map((series) => ({ name: series.name || "数据", value: series.values[index] }))
      .filter((item) => item.value !== null && Number.isFinite(Number(item.value)));
    guide.setAttribute("x1", pointX);
    guide.setAttribute("x2", pointX);
    guide.setAttribute("opacity", "1");
    if (rows.length) {
      focusDot.setAttribute("cx", pointX);
      focusDot.setAttribute("cy", y(Number(rows[0].value)));
      focusDot.setAttribute("opacity", "1");
    } else {
      focusDot.setAttribute("opacity", "0");
    }
    tooltip.replaceChildren();
    const label = document.createElement("span");
    label.textContent = `相对日期 ${chart.labels[index]}`;
    tooltip.append(label);
    rows.forEach((item) => {
      const value = document.createElement("strong");
      value.textContent = `${item.name}：${Number(item.value).toLocaleString("zh-CN", { maximumFractionDigits: 2 })}${chart.unit ? ` ${chart.unit}` : ""}`;
      tooltip.append(value);
    });
    if (!rows.length) {
      const missing = document.createElement("strong");
      missing.textContent = "该日期无记录，折线连接相邻有数据日期";
      tooltip.append(missing);
    }
    tooltip.hidden = false;
    tooltip.style.left = `${Math.max(48, Math.min(bounds.width - 48, pointX / 640 * bounds.width))}px`;
    const focusY = rows.length ? y(Number(rows[0].value)) : padding.top;
    tooltip.style.top = `${Math.max(8, focusY / 220 * bounds.height - 8)}px`;
  });
  capture.addEventListener("mouseleave", () => {
    guide.setAttribute("opacity", "0");
    focusDot.setAttribute("opacity", "0");
    tooltip.hidden = true;
  });
}

// 纵轴数值使用易读缩写，悬停提示仍显示原始精确值。
function formatChartNumber(value) {
  const number = Number(value);
  if (Math.abs(number) >= 100000000) return `${(number / 100000000).toFixed(1)}亿`;
  if (Math.abs(number) >= 10000) return `${(number / 10000).toFixed(number >= 100000 ? 0 : 1)}万`;
  return number.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

function addStatusRow(container, text, state) {
  const row = document.createElement("div");
  row.className = `status-item ${state}`;
  const mark = document.createElement("span"); mark.className = "status-mark";
  const label = document.createElement("span"); label.textContent = text;
  row.append(mark, label); container.append(row);
  chatElement.scrollTop = chatElement.scrollHeight;
  return row;
}

function finishStatusRow(row, success, text) {
  if (!row) return;
  row.classList.remove("active");
  row.classList.add(success ? "success" : "error");
  row.lastElementChild.textContent = text;
}

function addToolStepRow(container, data, active = true) {
  const row = document.createElement("div");
  const state = active ? "active" : data.ok === false ? "error" : "success";
  row.className = `status-item tool-step ${state}`;
  row.dataset.stepId = data.step_id || "";
  const mark = document.createElement("span");
  mark.className = "status-mark";
  const content = document.createElement("span");
  content.className = "status-content";
  const title = document.createElement("span");
  title.className = "status-title";
  title.textContent = `${data.step_number ? `第 ${data.step_number} 步 · ` : ""}${data.label || toolInformation[data.name || data.tool]?.[0] || data.name || data.tool}`;
  const detail = document.createElement("span");
  detail.className = "status-detail";
  const entries = Object.entries(data.arguments || {});
  detail.textContent = entries.length ? `参数：${formatToolArguments(data.arguments)}` : "无额外参数";
  const summary = document.createElement("span");
  summary.className = "status-summary";
  summary.textContent = active ? "执行中…" : data.summary || (data.ok === false ? "执行失败" : "查询完成");
  const duration = document.createElement("span");
  duration.className = "status-duration";
  duration.textContent = data.duration_ms ? `${data.duration_ms} ms` : "";
  content.append(title, detail, summary);
  row.append(mark, content, duration);
  container.append(row);
  chatElement.scrollTop = chatElement.scrollHeight;
  return row;
}

function finishToolStepRow(row, data) {
  if (!row) return;
  row.classList.remove("active");
  row.classList.add(data.success ? "success" : "error");
  row.querySelector(".status-summary").textContent = data.summary || (data.success ? "查询完成" : "执行失败");
  row.querySelector(".status-duration").textContent = data.duration_ms ? `${data.duration_ms} ms` : "";
  chatElement.scrollTop = chatElement.scrollHeight;
}
