/* Shared helpers for the Vendor Tax Tools pages. */
(function () {
  "use strict";
  window.VT = {
    $: function (id) { return document.getElementById(id); },
    esc: function (s) {
      return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
        return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
      });
    },
    note: function (id, text, isErr) {
      var el = document.getElementById(id);
      el.innerHTML = text ? '<div class="msg' + (isErr ? " err" : "") + '">' + VT.esc(text) + "</div>" : "";
    },
    post: function (url, body) {
      return fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) })
        .then(function (r) {
          return r.json().then(function (j) {
            if (r.status === 404) throw new Error("The server is running old code. Stop it (Ctrl+C) and run 'python app.py' again, then reload this page.");
            if (!r.ok) throw new Error(j.error || "Request failed");
            return j;
          });
        });
    }
  };

  // ---- "i" info buttons: put data-info="text" on any field, button or heading ----
  var pop = null, current = null;
  function closeInfo(returnFocus) {
    if (current) { current.setAttribute("aria-expanded", "false"); if (returnFocus) current.focus({ preventScroll: true }); current = null; }
    if (pop) pop.hidden = true;
  }
  function openInfo(btn) {
    if (!pop) { pop = document.createElement("div"); pop.id = "infoPop"; pop.setAttribute("role", "note"); pop.hidden = true; document.body.appendChild(pop); }
    closeInfo(false);
    pop.textContent = btn.dataset.text;
    pop.hidden = false;
    var r = btn.getBoundingClientRect(), w = pop.offsetWidth, h = pop.offsetHeight;
    var left = Math.max(8, Math.min(r.left + r.width / 2 - w / 2, window.innerWidth - w - 8));
    var top = r.bottom + 8;
    if (top + h > window.innerHeight - 8) top = Math.max(8, r.top - h - 8);
    pop.style.left = left + "px"; pop.style.top = top + "px";
    current = btn; btn.setAttribute("aria-expanded", "true");
  }
  function labelOf(el) {
    var named = el.getAttribute("data-info-name");
    if (named) return named;
    for (var i = 0; i < el.childNodes.length; i++) {
      var n = el.childNodes[i];
      if (n.nodeType === 3 && n.textContent.trim()) return n.textContent.trim();
    }
    return (el.textContent || "this item").trim().replace(/\s+/g, " ").slice(0, 40);
  }
  VT.initInfo = function (root) {
    (root || document).querySelectorAll("[data-info]:not([data-info-ready])").forEach(function (el) {
      el.setAttribute("data-info-ready", "1");
      var b = document.createElement("button");
      b.type = "button"; b.className = "ibtn"; b.textContent = "i";
      b.setAttribute("aria-label", "About " + labelOf(el)); b.setAttribute("aria-expanded", "false");
      b.dataset.text = el.getAttribute("data-info");
      if (el.matches("label, h2, h3, th, .drop")) el.appendChild(b); else el.insertAdjacentElement("afterend", b);
      b.addEventListener("click", function (e) { e.preventDefault(); e.stopPropagation(); if (current === b) closeInfo(false); else openInfo(b); });
    });
  };
  document.addEventListener("click", function (e) { if (current && !(pop && pop.contains(e.target))) closeInfo(false); });
  document.addEventListener("keydown", function (e) { if (e.key === "Escape" && current) closeInfo(true); });
  window.addEventListener("resize", function () { closeInfo(false); });
  window.addEventListener("scroll", function () { closeInfo(false); }, true);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", function () { VT.initInfo(); });
  else VT.initInfo();

  // Tooltip for marks (values may come from the portal, so only textContent is used).
  VT.bindTip = function (el, value, label) {
    var tip = document.getElementById("tip");
    if (!tip) { tip = document.createElement("div"); tip.id = "tip"; tip.setAttribute("role", "tooltip"); tip.hidden = true; document.body.appendChild(tip); }
    function show(x, y) {
      tip.replaceChildren();
      var s = document.createElement("strong"); s.textContent = value;
      var l = document.createElement("span"); l.textContent = label;
      tip.append(s, l);
      tip.hidden = false;
      tip.style.left = Math.max(8, Math.min(x + 14, window.innerWidth - tip.offsetWidth - 8)) + "px";
      tip.style.top = Math.max(8, Math.min(y + 14, window.innerHeight - tip.offsetHeight - 8)) + "px";
    }
    function hide() { tip.hidden = true; }
    el.addEventListener("pointermove", function (e) { show(e.clientX, e.clientY); });
    el.addEventListener("pointerleave", hide);
    el.addEventListener("focus", function () { var r = el.getBoundingClientRect(); show(r.left + r.width / 2, r.top); });
    el.addEventListener("blur", hide);
  };

  // ---- Excel export: builds a real .xlsx in the browser (no libraries, no upload) ----
  // sheets: [{ name, rows: [[cell, ...], ...] }]; first row is the header. Cells are strings or numbers.
  var CRC = (function () {
    var t = [];
    for (var n = 0; n < 256; n++) { var c = n; for (var k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; }
    return t;
  })();
  function crc32(b) { var c = 0xFFFFFFFF; for (var i = 0; i < b.length; i++) c = CRC[(c ^ b[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; }
  function xesc(s) { return String(s).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }).replace(/[\u0000-\u0008\u000B\u000C\u000E-\u001F]/g, ""); }
  function colName(i) { var s = ""; for (i++; i > 0; i = Math.floor((i - 1) / 26)) s = String.fromCharCode(65 + (i - 1) % 26) + s; return s; }

  function sheetXml(rows) {
    var widths = [];
    rows.forEach(function (r) { r.forEach(function (v, i) { widths[i] = Math.min(60, Math.max(widths[i] || 8, String(v == null ? "" : v).length + 2)); }); });
    var x = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">' +
      '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>' +
      widths.map(function (w, i) { return '<col min="' + (i + 1) + '" max="' + (i + 1) + '" width="' + w + '" customWidth="1"/>'; }).join("") + "</cols><sheetData>";
    rows.forEach(function (r, ri) {
      x += '<row r="' + (ri + 1) + '">';
      r.forEach(function (v, ci) {
        if (v == null || v === "") return;
        var ref = colName(ci) + (ri + 1), st = ri === 0 ? ' s="1"' : "";
        x += typeof v === "number" && isFinite(v) ? '<c r="' + ref + '"' + st + "><v>" + v + "</v></c>"
          : '<c r="' + ref + '" t="inlineStr"' + st + "><is><t xml:space=\"preserve\">" + xesc(v) + "</t></is></c>";
      });
      x += "</row>";
    });
    return x + "</sheetData></worksheet>";
  }

  function zip(files) {  // files: [{name, data(Uint8Array)}], stored (no compression)
    var enc = new TextEncoder(), parts = [], central = [], offset = 0;
    function u16(n) { return [n & 255, (n >> 8) & 255]; }
    function u32(n) { return [n & 255, (n >> 8) & 255, (n >> 16) & 255, (n >>> 24) & 255]; }
    files.forEach(function (f) {
      var name = enc.encode(f.name), crc = crc32(f.data), size = f.data.length;
      var head = [].concat(u32(0x04034b50), u16(20), u16(0x0800), u16(0), u16(0), u16(0x21), u32(crc), u32(size), u32(size), u16(name.length), u16(0));
      parts.push(new Uint8Array(head), name, f.data);
      central.push({ name: name, crc: crc, size: size, offset: offset });
      offset += head.length + name.length + size;
    });
    var cdStart = offset;
    central.forEach(function (c) {
      var h = [].concat(u32(0x02014b50), u16(20), u16(20), u16(0x0800), u16(0), u16(0), u16(0x21), u32(c.crc), u32(c.size), u32(c.size),
        u16(c.name.length), u16(0), u16(0), u16(0), u16(0), u32(0), u32(c.offset));
      parts.push(new Uint8Array(h), c.name);
      offset += h.length + c.name.length;
    });
    parts.push(new Uint8Array([].concat(u32(0x06054b50), u16(0), u16(0), u16(central.length), u16(central.length), u32(offset - cdStart), u32(cdStart), u16(0))));
    return new Blob(parts, { type: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" });
  }

  VT.xlsx = function (filename, sheets) {
    var enc = new TextEncoder(), NS = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"', R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"';
    var HDR = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>';
    var used = {}, names = sheets.map(function (s) {
      var n = String(s.name).replace(/[\\\/?*\[\]:]/g, " ").slice(0, 31) || "Sheet", base = n, k = 2;
      while (used[n.toLowerCase()]) n = base.slice(0, 28) + " " + k++;
      used[n.toLowerCase()] = 1; return n;
    });
    var files = [
      { name: "[Content_Types].xml", text: HDR + '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>' +
        sheets.map(function (s, i) { return '<Override PartName="/xl/worksheets/sheet' + (i + 1) + '.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'; }).join("") + "</Types>" },
      { name: "_rels/.rels", text: HDR + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>' },
      { name: "xl/workbook.xml", text: HDR + "<workbook " + NS + " " + R + "><sheets>" + names.map(function (n, i) { return '<sheet name="' + xesc(n) + '" sheetId="' + (i + 1) + '" r:id="rId' + (i + 1) + '"/>'; }).join("") + "</sheets></workbook>" },
      { name: "xl/_rels/workbook.xml.rels", text: HDR + '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
        sheets.map(function (s, i) { return '<Relationship Id="rId' + (i + 1) + '" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet' + (i + 1) + '.xml"/>'; }).join("") +
        '<Relationship Id="rId' + (sheets.length + 1) + '" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' },
      { name: "xl/styles.xml", text: HDR + "<styleSheet " + NS + '><fonts count="2"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts><fills count="3"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FFE8E6F7"/></patternFill></fill></fills><borders count="1"><border/></borders><cellStyleXfs count="1"><xf/></cellStyleXfs><cellXfs count="2"><xf/><xf fontId="1" fillId="2" applyFont="1" applyFill="1"/></cellXfs></styleSheet>' }
    ].concat(sheets.map(function (s, i) { return { name: "xl/worksheets/sheet" + (i + 1) + ".xml", text: sheetXml(s.rows) }; }));
    var blob = zip(files.map(function (f) { return { name: f.name, data: enc.encode(f.text) }; }));
    var a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = filename;
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 2000);
  };

  // ---- who is signed in: name and a Sign out link in the top bar (only when Microsoft sign-in is on) ----
  function userChip() {
    var bar = document.querySelector(".topbar");
    if (!bar || location.pathname === "/login.html" || !window.fetch) return;
    fetch("/auth/me", { credentials: "same-origin", cache: "no-store" }).then(function (r) { return r.ok ? r.json() : null; }).then(function (j) {
      if (!j) j = { configured: false, authenticated: false };   /* older server without /auth/me: behave as demo mode */
      var chip = document.createElement("div");
      chip.className = "userchip";
      var out = document.createElement("a");
      out.textContent = "Sign out";
      out.addEventListener("click", function () { try { sessionStorage.removeItem("vt_entered"); } catch (e) {} });
      if (j.authenticated) {
        var n = document.createElement("span");
        n.className = "uname"; n.textContent = j.name || j.email || "Signed in"; n.title = j.email || "";
        out.href = "/auth/logout";
        chip.appendChild(n); chip.appendChild(out);
      } else if (!j.configured) {
        /* demo mode: no Microsoft account, but Sign out still returns to the login page */
        chip.className = "userchip localmode";
        out.href = "/login.html?signedout=1";
        chip.appendChild(out);
      } else return;
      var back = bar.querySelector(".back");
      bar.insertBefore(chip, back || bar.querySelector(".themeseg") || null);
    }).catch(function () { /* the chip is optional */ });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", userChip); else userChip();
})();
