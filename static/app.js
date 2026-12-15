/* Fiao frontend - vanilla JS, textContent-only XSS protection, 4-vertex manual boxes, CoDi QR/Push */

(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";
  const STORAGE_KEY = "fiao_my_puestos_v1";

  const state = {
    view: "home",
    demoMode: true,
    puestoId: null,
    editToken: null,
    puestoData: null,
    sellerData: null,
    buyerData: null,
    activeFotoId: null,
    routeSeq: 0,
    uploadingFoto: false,
    cobroSubmitting: false,
    selectedItemIds: new Set(),
    drawMode: false,
    drawingBox: null,
    activePointerId: null,
    editingItemId: null,
    highlightedItemId: null,
    pendingBox: null,
    activeCobro: null,
    cobroPollTimer: null,
    cobroCountdownTimer: null,
    sellerPollTimer: null,
    buyerPollTimer: null,
    fotoPreviewUrl: null,
    cobroPaidTimestamp: null,
  };

  function el(id) {
    return document.getElementById(id);
  }

  function formatMXN(centavos) {
    const pesos = (Number(centavos || 0) / 100).toFixed(2);
    return "$" + pesos + " MXN";
  }

  function showToast(message, kind) {
    const toast = el("global-toast");
    toast.textContent = message;
    toast.className = "toast" + (kind === "error" ? " toast-error" : kind === "ok" ? " toast-ok" : "");
    window.clearTimeout(showToast._timer);
    showToast._timer = window.setTimeout(() => {
      toast.classList.add("hidden");
    }, 5000);
  }

  function setDemoMode(isDemo) {
    state.demoMode = Boolean(isDemo);
    const pill = el("demo-pill");
    if (state.demoMode) {
      pill.classList.remove("hidden");
    } else {
      pill.classList.add("hidden");
    }
  }

  function clearChildren(node) {
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function saveMyPuesto(puestoId, nombre, editToken) {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      const list = raw ? JSON.parse(raw) : [];
      const filtered = list.filter((entry) => entry.id !== puestoId);
      filtered.unshift({ id: puestoId, nombre, edit_token: editToken });
      localStorage.setItem(STORAGE_KEY, JSON.stringify(filtered.slice(0, 12)));
    } catch (_err) {
      // Ignore storage quota errors
    }
  }

  function getMyPuestos() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      return raw ? JSON.parse(raw) : [];
    } catch (_err) {
      return [];
    }
  }

  function stopAllTimers() {
    if (state.cobroPollTimer) {
      window.clearInterval(state.cobroPollTimer);
      state.cobroPollTimer = null;
    }
    if (state.cobroCountdownTimer) {
      window.clearInterval(state.cobroCountdownTimer);
      state.cobroCountdownTimer = null;
    }
    if (state.sellerPollTimer) {
      window.clearInterval(state.sellerPollTimer);
      state.sellerPollTimer = null;
    }
    if (state.buyerPollTimer) {
      window.clearInterval(state.buyerPollTimer);
      state.buyerPollTimer = null;
    }
  }

  function navigateTo(url) {
    stopAllTimers();
    window.history.pushState({}, "", url);
    routeCurrentUrl();
  }

  async function apiFetch(url, options) {
    const resp = await fetch(url, options);
    const contentType = resp.headers.get("content-type") || "";
    const data = contentType.includes("application/json") ? await resp.json() : null;
    if (!resp.ok) {
      const detail = (data && (data.detail || data.message)) || ("Error HTTP " + resp.status);
      throw new Error(String(detail));
    }
    return data;
  }

  // Render QR onto solid white canvas so mobile banking gallery scanners read it reliably.
  function renderQrToCanvas(canvas, text, targetSizePx) {
    if (typeof window.qrcode !== "function") {
      throw new Error("Librería QR no disponible");
    }
    const qr = window.qrcode(0, "L");
    qr.addData(text);
    qr.make();

    const count = qr.getModuleCount();
    const quiet = 4;
    const totalModules = count + quiet * 2;
    const cellSize = Math.max(4, Math.floor((targetSizePx || 280) / totalModules));
    const dim = totalModules * cellSize;

    canvas.width = dim;
    canvas.height = dim;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#FFFFFF";
    ctx.fillRect(0, 0, dim, dim);

    ctx.fillStyle = "#000000";
    for (let r = 0; r < count; r += 1) {
      for (let c = 0; c < count; c += 1) {
        if (qr.isDark(r, c)) {
          ctx.fillRect((c + quiet) * cellSize, (r + quiet) * cellSize, cellSize, cellSize);
        }
      }
    }
  }

  function downloadCanvasPng(canvas, filename) {
    canvas.toBlob((blob) => {
      if (!blob) return;
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    }, "image/png");
  }

  // ---------------- HOME VIEW ----------------
  function updateFotoDropzonePreview(file) {
    if (state.fotoPreviewUrl) {
      URL.revokeObjectURL(state.fotoPreviewUrl);
      state.fotoPreviewUrl = null;
    }
    const placeholder = el("puesto-foto-placeholder");
    const preview = el("puesto-foto-preview");
    const previewImg = el("puesto-foto-preview-img");
    const filenameEl = el("puesto-foto-filename");
    if (!file) {
      placeholder.classList.remove("hidden");
      preview.classList.add("hidden");
      previewImg.removeAttribute("src");
      filenameEl.textContent = "";
      return;
    }
    state.fotoPreviewUrl = URL.createObjectURL(file);
    previewImg.src = state.fotoPreviewUrl;
    filenameEl.textContent = file.name || "foto-mesa.jpg";
    placeholder.classList.add("hidden");
    preview.classList.remove("hidden");
  }

  async function loadHomeView() {
    const seq = state.routeSeq;
    state.view = "home";
    el("page-toldo").classList.remove("hidden");
    el("view-home").classList.remove("hidden");
    el("view-seller").classList.add("hidden");
    el("view-buyer").classList.add("hidden");

    renderMyPuestos();
    try {
      const data = await apiFetch("/api/puestos");
      if (seq !== state.routeSeq) return;
      setDemoMode(data.demo_mode);
      renderExamplePuestos(data.puestos || []);
    } catch (err) {
      if (seq !== state.routeSeq) return;
      showToast(err.message, "error");
    }
  }

  function renderExamplePuestos(puestos) {
    const resetBtn = el("reset-examples-home-btn");
    if (puestos.some((p) => p.vendidos > 0)) {
      resetBtn.classList.remove("hidden");
    } else {
      resetBtn.classList.add("hidden");
    }

    const container = el("example-puestos-list");
    clearChildren(container);

    puestos.forEach((p) => {
      const card = document.createElement("article");
      card.className = "puesto-card";

      const img = document.createElement("img");
      img.src = p.imagen_url;
      img.alt = p.nombre;
      card.appendChild(img);

      const body = document.createElement("div");
      body.className = "puesto-card-body";

      const title = document.createElement("strong");
      title.textContent = p.nombre;
      body.appendChild(title);

      const chips = document.createElement("div");
      chips.className = "puesto-card-chips";

      const dispChip = document.createElement("span");
      dispChip.className = "legend-chip legend-disp";
      dispChip.textContent =
        "● " + p.disponibles + (p.disponibles === 1 ? " disponible" : " disponibles");
      chips.appendChild(dispChip);

      const vendChip = document.createElement("span");
      vendChip.className = "legend-chip legend-vend";
      vendChip.textContent =
        "✕ " + p.vendidos + (p.vendidos === 1 ? " vendido" : " vendidos");
      chips.appendChild(vendChip);

      body.appendChild(chips);

      const actions = document.createElement("div");
      actions.className = "puesto-card-actions";

      const openBtn = document.createElement("a");
      openBtn.href = "/p/" + encodeURIComponent(p.id);
      openBtn.className = "btn btn-primary btn-block";
      openBtn.textContent = "Probar este puesto";
      openBtn.addEventListener("click", (ev) => {
        ev.preventDefault();
        navigateTo("/p/" + encodeURIComponent(p.id));
      });

      actions.appendChild(openBtn);
      body.appendChild(actions);
      card.appendChild(body);
      container.appendChild(card);
    });
  }

  function renderMyPuestos() {
    const list = getMyPuestos();
    const block = el("my-puestos-block");
    const container = el("my-puestos-list");
    clearChildren(container);

    if (!list.length) {
      block.classList.add("hidden");
      return;
    }
    block.classList.remove("hidden");

    list.forEach((p) => {
      const card = document.createElement("article");
      card.className = "puesto-card";
      const body = document.createElement("div");
      body.className = "puesto-card-body";

      const title = document.createElement("strong");
      title.textContent = p.nombre;
      body.appendChild(title);

      const actions = document.createElement("div");
      actions.className = "puesto-card-actions";

      const editLink = document.createElement("a");
      const sellerUrl = "/v/" + encodeURIComponent(p.id) + "?token=" + encodeURIComponent(p.edit_token);
      editLink.href = sellerUrl;
      editLink.className = "btn btn-secondary";
      editLink.textContent = "Panel vendedor";
      editLink.addEventListener("click", (ev) => {
        ev.preventDefault();
        navigateTo(sellerUrl);
      });

      const buyerLink = document.createElement("a");
      const buyerUrl = "/p/" + encodeURIComponent(p.id);
      buyerLink.href = buyerUrl;
      buyerLink.className = "btn btn-outline";
      buyerLink.textContent = "Vista comprador";
      buyerLink.addEventListener("click", (ev) => {
        ev.preventDefault();
        navigateTo(buyerUrl);
      });

      actions.appendChild(editLink);
      actions.appendChild(buyerLink);
      body.appendChild(actions);
      card.appendChild(body);
      container.appendChild(card);
    });
  }

  // ---------------- SVG POLYGON RENDERING ----------------
  function polygonCentroid(points, w, h) {
    if (!points || !points.length) return { x: w / 2, y: h / 2 };
    if (points.length < 3) {
      let sx = 0;
      let sy = 0;
      points.forEach((pt) => {
        sx += pt[0] * w;
        sy += pt[1] * h;
      });
      return { x: sx / points.length, y: sy / points.length };
    }

    let doubleArea = 0;
    let cx = 0;
    let cy = 0;
    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;

    for (let i = 0; i < points.length; i += 1) {
      const x0 = points[i][0] * w;
      const y0 = points[i][1] * h;
      const next = points[(i + 1) % points.length];
      const x1 = next[0] * w;
      const y1 = next[1] * h;
      const cross = x0 * y1 - x1 * y0;
      doubleArea += cross;
      cx += (x0 + x1) * cross;
      cy += (y0 + y1) * cross;
      if (x0 < minX) minX = x0;
      if (x0 > maxX) maxX = x0;
      if (y0 < minY) minY = y0;
      if (y0 > maxY) maxY = y0;
    }

    if (Math.abs(doubleArea) < 1e-3) {
      return { x: (minX + maxX) / 2, y: (minY + maxY) / 2 };
    }
    return {
      x: cx / (3 * doubleArea),
      y: cy / (3 * doubleArea),
    };
  }

  function renderSvgPolygons(svgNode, width, height, items, mode) {
    clearChildren(svgNode);
    svgNode.setAttribute("viewBox", "0 0 " + width + " " + height);

    const polysGroup = document.createElementNS(SVG_NS, "g");
    polysGroup.setAttribute("class", "svg-polygons-layer");
    const labelsGroup = document.createElementNS(SVG_NS, "g");
    labelsGroup.setAttribute("class", "svg-labels-layer");
    labelsGroup.style.pointerEvents = "none";
    svgNode.appendChild(polysGroup);
    svgNode.appendChild(labelsGroup);

    const labelScale = Math.max(0.48, Math.min(1.05, Math.max(width, height) / 1150));
    const isBuyer = mode === "buyer";
    const renderedW = svgNode.clientWidth || Math.min(window.innerWidth || 390, 980);
    const unitsPerPx = width / Math.max(280, renderedW);
    const fontSize = isBuyer
      ? Math.max(Math.round(21 * labelScale), Math.ceil(13.5 * unitsPerPx))
      : Math.round(21 * labelScale);
    const boxHeight = isBuyer ? Math.round(fontSize * 1.62) : Math.round(33 * labelScale);
    const halfBoxH = boxHeight / 2;
    const charWidth = isBuyer ? fontSize * 0.6 : 13.2 * labelScale;
    const padX = isBuyer ? Math.round(fontSize * 0.85) : Math.round(20 * labelScale);
    const rx = isBuyer ? Math.round(boxHeight * 0.28) : Math.round(10 * labelScale);
    const strokeW = Math.max(2, Math.round(4.2 * labelScale));

    items.forEach((item, idx) => {
      const itemNum = idx + 1;
      const isBuyerSelected = isBuyer && state.selectedItemIds.has(item.id);
      const ptsAttr = (item.polygon || [])
        .map((pt) => (pt[0] * width).toFixed(1) + "," + (pt[1] * height).toFixed(1))
        .join(" ");

      const poly = document.createElementNS(SVG_NS, "polygon");
      poly.setAttribute("points", ptsAttr);

      let cls = "poly-disponible";
      if (item.estado === "vendido") {
        cls = "poly-vendido";
      } else if (item.estado === "apartado") {
        cls = "poly-apartado";
      } else if (
        isBuyerSelected ||
        (mode === "seller" && (state.editingItemId === item.id || state.highlightedItemId === item.id))
      ) {
        cls = "poly-selected";
      }
      poly.setAttribute("class", cls);
      poly.style.strokeWidth = (cls === "poly-selected" ? Math.round(strokeW * 1.45) : strokeW) + "px";

      poly.addEventListener("click", (ev) => {
        if (state.drawMode) return;
        ev.stopPropagation();
        if (mode === "seller") {
          openEditItemModal(item, itemNum);
        } else {
          toggleBuyerItem(item);
        }
      });
      polysGroup.appendChild(poly);

      const rawCenter = polygonCentroid(item.polygon, width, height);
      let labelText;
      if (mode === "seller") {
        if (item.estado === "vendido") {
          labelText = "#" + itemNum + " VENDIDO";
        } else if (item.estado === "apartado") {
          labelText = "#" + itemNum + " APARTADO";
        } else {
          labelText = "#" + itemNum + " · " + formatMXN(item.precio_centavos).replace(" MXN", "");
        }
      } else {
        const shortPrice =
          item.precio_centavos % 100 === 0
            ? "$" + (item.precio_centavos / 100).toFixed(0)
            : formatMXN(item.precio_centavos).replace(" MXN", "");
        labelText =
          item.estado === "vendido"
            ? "VENDIDO"
            : item.estado === "apartado"
            ? "◐ APARTADO"
            : isBuyerSelected
            ? "✓ " + shortPrice
            : shortPrice;
      }

      const minBoxW = isBuyer ? Math.round(fontSize * 2.4) : Math.round(88 * labelScale);
      const boxWidth = Math.round(Math.max(minBoxW, labelText.length * charWidth + padX));
      const minCx = Math.min(width / 2, boxWidth / 2 + 4);
      const maxCx = Math.max(width / 2, width - boxWidth / 2 - 4);
      const minCy = Math.min(height / 2, halfBoxH + 4);
      const maxCy = Math.max(height / 2, height - halfBoxH - 4);
      const center = {
        x: Math.max(minCx, Math.min(maxCx, rawCenter.x)),
        y: Math.max(minCy, Math.min(maxCy, rawCenter.y)),
      };

      if (isBuyer && item.estado === "disponible") {
        const hitSize = Math.ceil(46 * unitsPerPx);
        const hitW = Math.max(boxWidth, hitSize);
        const hitH = Math.max(boxHeight, hitSize);
        const hitRect = document.createElementNS(SVG_NS, "rect");
        hitRect.setAttribute("x", Math.max(0, center.x - hitW / 2).toFixed(1));
        hitRect.setAttribute("y", Math.max(0, center.y - hitH / 2).toFixed(1));
        hitRect.setAttribute("width", String(Math.min(width, hitW)));
        hitRect.setAttribute("height", String(Math.min(height, hitH)));
        hitRect.setAttribute("fill", "transparent");
        hitRect.setAttribute("stroke", "none");
        hitRect.style.cursor = "pointer";
        hitRect.addEventListener("click", (ev) => {
          if (state.drawMode) return;
          ev.stopPropagation();
          toggleBuyerItem(item);
        });
        polysGroup.insertBefore(hitRect, polysGroup.firstChild);
      }

      const rect = document.createElementNS(SVG_NS, "rect");
      rect.setAttribute("x", (center.x - boxWidth / 2).toFixed(1));
      rect.setAttribute("y", (center.y - halfBoxH).toFixed(1));
      rect.setAttribute("width", String(boxWidth));
      rect.setAttribute("height", String(boxHeight));
      rect.setAttribute("rx", String(rx));
      rect.setAttribute(
        "class",
        "svg-label-bg" +
          (item.estado === "vendido"
            ? " vendido"
            : item.estado === "apartado"
            ? " apartado"
            : isBuyerSelected
            ? " selected"
            : "")
      );
      rect.style.strokeWidth = Math.max(1.5, (item.estado === "vendido" ? 2.4 : 1.5) * unitsPerPx).toFixed(1) + "px";
      rect.style.pointerEvents = "none";

      const textEl = document.createElementNS(SVG_NS, "text");
      textEl.setAttribute("x", center.x.toFixed(1));
      textEl.setAttribute("y", center.y.toFixed(1));
      textEl.setAttribute(
        "class",
        "svg-label-text" +
          (item.estado === "vendido"
            ? " vendido"
            : item.estado === "apartado"
            ? " apartado"
            : isBuyerSelected
            ? " selected"
            : "")
      );
      textEl.style.fontSize = fontSize + "px";
      textEl.textContent = labelText;

      if (item.estado === "vendido") {
        const stampGroup = document.createElementNS(SVG_NS, "g");
        stampGroup.setAttribute("class", "svg-stamp-vendido");
        stampGroup.setAttribute(
          "transform",
          "rotate(-8 " + center.x.toFixed(1) + " " + center.y.toFixed(1) + ")"
        );
        stampGroup.appendChild(rect);
        stampGroup.appendChild(textEl);
        labelsGroup.appendChild(stampGroup);
      } else {
        labelsGroup.appendChild(rect);
        labelsGroup.appendChild(textEl);
      }
    });

    const draftBox =
      state.drawingBox ||
      (state.pendingBox
        ? {
            x1: state.pendingBox[0],
            y1: state.pendingBox[1],
            x2: state.pendingBox[2],
            y2: state.pendingBox[3],
          }
        : null);

    if (mode === "seller" && draftBox) {
      const x1 = Math.min(draftBox.x1, draftBox.x2) * width;
      const y1 = Math.min(draftBox.y1, draftBox.y2) * height;
      const rw = Math.abs(draftBox.x2 - draftBox.x1) * width;
      const rh = Math.abs(draftBox.y2 - draftBox.y1) * height;
      const draftRect = document.createElementNS(SVG_NS, "rect");
      draftRect.setAttribute("x", x1.toFixed(1));
      draftRect.setAttribute("y", y1.toFixed(1));
      draftRect.setAttribute("width", rw.toFixed(1));
      draftRect.setAttribute("height", rh.toFixed(1));
      draftRect.setAttribute("class", "poly-draft-box");
      svgNode.appendChild(draftRect);
    }
  }

  function getPuestoFotos(puesto) {
    if (puesto && Array.isArray(puesto.fotos) && puesto.fotos.length > 0) {
      return puesto.fotos;
    }
    return [
      {
        id: null,
        imagen_url: puesto.imagen_url,
        imagen_width: puesto.imagen_width,
        imagen_height: puesto.imagen_height,
        orden: 0,
      },
    ];
  }

  function resolveActiveFoto(puesto) {
    const fotos = getPuestoFotos(puesto);
    let found = fotos.find((f) => f.id === state.activeFotoId);
    if (!found) {
      found = fotos[0];
      state.activeFotoId = found.id;
    }
    return found;
  }

  function filterItemsForFoto(items, activeFoto, totalFotos) {
    if (totalFotos <= 1 || !activeFoto || activeFoto.id == null) {
      return items || [];
    }
    return (items || []).filter((it) => it.foto_id === activeFoto.id);
  }

  function renderFotosTabs(containerEl, fotos, items, mode) {
    clearChildren(containerEl);
    if (!fotos || fotos.length <= 1) {
      containerEl.classList.add("hidden");
      return;
    }
    containerEl.classList.remove("hidden");

    fotos.forEach((foto, idx) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isActive = foto.id === state.activeFotoId;
      btn.className = "foto-tab" + (isActive ? " active" : "");

      const thumb = document.createElement("img");
      thumb.src = foto.imagen_url;
      thumb.alt = "Foto " + (idx + 1);
      thumb.className = "foto-tab-thumb";
      btn.appendChild(thumb);

      const fotoItems = (items || []).filter((it) => it.foto_id === foto.id);
      const label = document.createElement("span");
      if (mode === "seller") {
        label.textContent = "Foto " + (idx + 1) + " (" + fotoItems.length + ")";
      } else {
        const sel = fotoItems.filter((it) => state.selectedItemIds.has(it.id)).length;
        label.textContent =
          "Foto " + (idx + 1) + (sel > 0 ? " · " + sel + " elegido" + (sel > 1 ? "s" : "") : "");
      }
      btn.appendChild(label);

      btn.addEventListener("click", () => {
        state.activeFotoId = foto.id;
        state.drawingBox = null;
        state.highlightedItemId = null;
        if (mode === "seller" && state.sellerData) {
          renderSellerView(state.sellerData);
        } else if (mode === "buyer" && state.buyerData) {
          renderBuyerView(state.buyerData);
        }
      });
      containerEl.appendChild(btn);
    });
  }

  // ---------------- SELLER VIEW ----------------
  async function loadSellerView(puestoId, token) {
    const seq = state.routeSeq;
    state.view = "seller";
    state.puestoId = puestoId;
    state.editToken = token;
    state.activeFotoId = null;
    state.sellerData = null;
    state.drawMode = false;
    updateDrawModeUI();

    el("page-toldo").classList.add("hidden");
    el("view-home").classList.add("hidden");
    el("view-seller").classList.remove("hidden");
    el("view-buyer").classList.add("hidden");

    if (!token) {
      showToast("Falta el token de edición en la URL", "error");
      return;
    }

    await refreshSellerData();
    if (seq !== state.routeSeq) return;

    state.sellerPollTimer = window.setInterval(() => {
      if (document.visibilityState === "hidden" || state.drawingBox || state.uploadingFoto) return;
      refreshSellerData(true);
    }, 2000);
  }

  async function refreshSellerData(silent) {
    if (silent && state.uploadingFoto) return;
    const seq = state.routeSeq;
    try {
      const data = await apiFetch(
        "/api/puestos/" + encodeURIComponent(state.puestoId) + "/ventas",
        { headers: { "X-Edit-Token": state.editToken } }
      );
      if (seq !== state.routeSeq || (silent && state.uploadingFoto)) return;
      setDemoMode(data.demo_mode);
      state.sellerData = data;
      renderSellerView(data);
    } catch (err) {
      if (seq !== state.routeSeq) return;
      if (!silent) showToast(err.message, "error");
    }
  }

  function renderSellerView(data) {
    state.sellerData = data;
    const puesto = data.puesto;
    const fotos = getPuestoFotos(puesto);
    const activeFoto = resolveActiveFoto(puesto);
    const activeItems = filterItemsForFoto(data.items, activeFoto, fotos.length);

    state.puestoData = {
      ...puesto,
      imagen_url: activeFoto.imagen_url,
      imagen_width: activeFoto.imagen_width,
      imagen_height: activeFoto.imagen_height,
      active_foto_id: activeFoto.id,
      items: activeItems,
    };

    el("seller-puesto-title").textContent = puesto.nombre;

    const addFotoBtn = el("seller-add-foto-btn");
    if (fotos.length >= 6) {
      addFotoBtn.disabled = true;
      addFotoBtn.textContent = "Límite 6 fotos";
    } else if (!state.uploadingFoto) {
      addFotoBtn.disabled = false;
      addFotoBtn.textContent = "+ Agregar otra foto";
    }

    const badge = el("seller-status-badge");
    const pubBtn = el("publish-puesto-btn");
    const previewLink = el("seller-preview-link");
    const shareCard = el("seller-share-card");

    if (puesto.publicado) {
      badge.textContent = "Publicado";
      badge.classList.add("published");
      pubBtn.textContent = "Publicado";
      pubBtn.disabled = true;
      previewLink.classList.remove("hidden");
      previewLink.href = "/p/" + encodeURIComponent(puesto.id);
      shareCard.classList.remove("hidden");

      const publicUrl = window.location.origin + "/p/" + encodeURIComponent(puesto.id);
      el("share-url-input").value = publicUrl;
      renderQrToCanvas(el("puesto-qr-canvas"), publicUrl, 210);
    } else {
      badge.textContent = "Borrador";
      badge.classList.remove("published");
      pubBtn.textContent = "Publicar puesto";
      pubBtn.disabled = false;
      previewLink.classList.add("hidden");
      shareCard.classList.add("hidden");
    }

    renderFotosTabs(el("seller-fotos-bar"), fotos, data.items, "seller");

    const img = el("seller-img");
    if (img.getAttribute("src") !== activeFoto.imagen_url) {
      img.src = activeFoto.imagen_url;
    }

    renderSvgPolygons(
      el("seller-svg"),
      activeFoto.imagen_width,
      activeFoto.imagen_height,
      activeItems,
      "seller"
    );

    renderSellerItemsList(activeItems, data.items.length, fotos.length);
    renderSellerVentas(data.resumen, data.ventas, data.alertas);
  }

  function renderSellerItemsList(items, totalAllCount, totalFotos) {
    el("seller-items-count").textContent =
      totalFotos > 1 ? items.length + " / " + totalAllCount : String(items.length);
    const list = el("seller-items-list");
    clearChildren(list);

    if (!items.length) {
      const empty = document.createElement("p");
      empty.className = "muted small";
      empty.textContent = "Aún no hay artículos marcados. Activa 'Dibujar caja (4 vértices)' y arrastra sobre un producto.";
      list.appendChild(empty);
      return;
    }

    items.forEach((item, idx) => {
      const itemNum = idx + 1;
      const row = document.createElement("div");
      row.className = "item-row";
      row.addEventListener("mouseenter", () => {
        if (!state.puestoData || state.drawingBox) return;
        state.highlightedItemId = item.id;
        renderSvgPolygons(
          el("seller-svg"),
          state.puestoData.imagen_width,
          state.puestoData.imagen_height,
          state.puestoData.items,
          "seller"
        );
      });
      row.addEventListener("mouseleave", () => {
        if (state.highlightedItemId !== item.id) return;
        state.highlightedItemId = null;
        if (!state.puestoData || state.drawingBox) return;
        renderSvgPolygons(
          el("seller-svg"),
          state.puestoData.imagen_width,
          state.puestoData.imagen_height,
          state.puestoData.items,
          "seller"
        );
      });

      const info = document.createElement("div");
      const nameEl = document.createElement("strong");
      nameEl.textContent = "#" + itemNum + " · " + item.nombre;
      info.appendChild(nameEl);

      const meta = document.createElement("div");
      meta.className = "muted small";
      meta.textContent = formatMXN(item.precio_centavos) + " · " + item.estado.toUpperCase();
      info.appendChild(meta);

      const actions = document.createElement("div");
      actions.className = "item-row-actions";

      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "btn btn-outline btn-sm";
      editBtn.textContent = "Editar";
      editBtn.addEventListener("click", () => openEditItemModal(item, itemNum));
      actions.appendChild(editBtn);

      if (item.estado === "disponible") {
        const quitBtn = document.createElement("button");
        quitBtn.type = "button";
        quitBtn.className = "btn btn-outline btn-sm btn-quit";
        quitBtn.textContent = "Quitar";
        quitBtn.addEventListener("click", () => deleteSellerItem(item.id));
        actions.appendChild(quitBtn);
      }

      row.appendChild(info);
      row.appendChild(actions);
      list.appendChild(row);
    });
  }

  function renderSellerVentas(resumen, ventas, alertas) {
    const resNode = el("seller-resumen");
    clearChildren(resNode);
    const boxes = [
      { label: "Disponibles", val: resumen.disponibles },
      { label: "Apartados", val: resumen.apartados },
      { label: "Vendidos", val: resumen.vendidos },
    ];
    boxes.forEach((b) => {
      const div = document.createElement("div");
      div.className = "resumen-box";
      const strong = document.createElement("strong");
      strong.textContent = String(b.val);
      const span = document.createElement("span");
      span.className = "muted small";
      span.textContent = b.label;
      div.appendChild(strong);
      div.appendChild(span);
      resNode.appendChild(div);
    });

    const alertasNode = el("seller-alertas-list");
    clearChildren(alertasNode);
    alertas.forEach((a) => {
      const row = document.createElement("div");
      row.className = "alerta-row";
      const label =
        a.resultado === "duplicado_qr"
          ? "Doble pago sobre el mismo QR (devolución manual)"
          : a.resultado === "tardio_conflicto"
          ? "Pago tardío en conflicto (devolución manual)"
          : "Monto recibido distinto al cobrado";
      row.textContent = "ALERTA · Ref #" + a.num_ref + " · " + formatMXN(a.amount_centavos) + " · " + label;
      alertasNode.appendChild(row);
    });

    const ventasNode = el("seller-ventas-list");
    clearChildren(ventasNode);
    if (!ventas.length && !alertas.length) {
      const empty = document.createElement("p");
      empty.className = "muted small";
      empty.textContent = "Sin ventas confirmadas todavía.";
      ventasNode.appendChild(empty);
      return;
    }

    ventas.forEach((v) => {
      const row = document.createElement("div");
      row.className = "venta-row";
      const names = (v.items || []).map((i) => i.nombre).join(", ");
      row.textContent =
        "PAGADO · Ref #" +
        v.num_ref +
        " (" +
        v.metodo.toUpperCase() +
        ") · Cobrado: " +
        formatMXN(v.amount_centavos) +
        (names ? " · " + names : "");
      ventasNode.appendChild(row);
    });
  }

  function updateDrawModeUI() {
    const btn = el("toggle-draw-btn");
    const stage = el("seller-stage");
    const hint = el("seller-draw-hint");
    if (state.drawMode) {
      btn.textContent = "Cancelar dibujo";
      btn.className = "btn btn-active-draw";
      stage.classList.add("drawing-active");
      hint.textContent =
        'Modo dibujo activo: arrastra sobre la foto para encerrar el objeto faltante en 4 vértices (o toca "Cancelar dibujo").';
    } else {
      btn.textContent = "+ Dibujar caja (4 vértices)";
      btn.className = "btn btn-secondary";
      stage.classList.remove("drawing-active");
      hint.textContent =
        'Toca cualquier polígono en la foto o en la lista para ajustar nombre, precio o descartarlo. Si faltó algún objeto, usa "+ Dibujar caja (4 vértices)".';
      state.drawingBox = null;
    }
  }

  function setupSellerDrawing() {
    const stage = el("seller-stage");

    function normCoords(ev) {
      const rect = stage.getBoundingClientRect();
      const x = Math.max(0, Math.min(1, (ev.clientX - rect.left) / rect.width));
      const y = Math.max(0, Math.min(1, (ev.clientY - rect.top) / rect.height));
      return { x, y };
    }

    stage.addEventListener("pointerdown", (ev) => {
      if (!state.drawMode || state.view !== "seller" || !state.puestoData) return;
      ev.preventDefault();
      state.activePointerId = ev.pointerId;
      stage.setPointerCapture(ev.pointerId);
      const pt = normCoords(ev);
      state.drawingBox = { x1: pt.x, y1: pt.y, x2: pt.x, y2: pt.y };
      renderSvgPolygons(
        el("seller-svg"),
        state.puestoData.imagen_width,
        state.puestoData.imagen_height,
        state.puestoData.items,
        "seller"
      );
    });

    stage.addEventListener("pointermove", (ev) => {
      if (!state.drawMode || !state.drawingBox || ev.pointerId !== state.activePointerId) return;
      const pt = normCoords(ev);
      state.drawingBox.x2 = pt.x;
      state.drawingBox.y2 = pt.y;
      renderSvgPolygons(
        el("seller-svg"),
        state.puestoData.imagen_width,
        state.puestoData.imagen_height,
        state.puestoData.items,
        "seller"
      );
    });

    function finishDraw(ev) {
      if (!state.drawMode || !state.drawingBox || ev.pointerId !== state.activePointerId) return;
      state.activePointerId = null;
      const b = state.drawingBox;
      state.drawingBox = null;

      const dx = Math.abs(b.x2 - b.x1);
      const dy = Math.abs(b.y2 - b.y1);
      if (dx < 0.02 || dy < 0.02) {
        showToast("Arrastra un recuadro más grande sobre el objeto", "error");
        renderSvgPolygons(
          el("seller-svg"),
          state.puestoData.imagen_width,
          state.puestoData.imagen_height,
          state.puestoData.items,
          "seller"
        );
        return;
      }

      state.drawMode = false;
      updateDrawModeUI();
      openNewItemModal([
        Number(Math.min(b.x1, b.x2).toFixed(4)),
        Number(Math.min(b.y1, b.y2).toFixed(4)),
        Number(Math.max(b.x1, b.x2).toFixed(4)),
        Number(Math.max(b.y1, b.y2).toFixed(4)),
      ]);
    }

    stage.addEventListener("pointerup", finishDraw);
    stage.addEventListener("pointercancel", finishDraw);
  }

  function openNewItemModal(box) {
    state.editingItemId = null;
    state.pendingBox = box;
    el("item-modal-title").textContent = "Nuevo artículo (4 vértices)";
    el("item-nombre-input").value = "";
    el("item-precio-input").value = "100.00";
    el("item-delete-btn").classList.add("hidden");
    el("item-modal").classList.remove("hidden");
    if (state.view === "seller" && state.puestoData) {
      renderSvgPolygons(
        el("seller-svg"),
        state.puestoData.imagen_width,
        state.puestoData.imagen_height,
        state.puestoData.items,
        "seller"
      );
    }
    el("item-nombre-input").focus();
  }

  function openEditItemModal(item, itemNum) {
    state.editingItemId = item.id;
    state.pendingBox = null;
    el("item-modal-title").textContent = "Editar artículo" + (itemNum ? " #" + itemNum : "");
    el("item-nombre-input").value = item.nombre;
    el("item-precio-input").value = (item.precio_centavos / 100).toFixed(2);
    if (item.estado === "disponible") {
      el("item-delete-btn").classList.remove("hidden");
    } else {
      el("item-delete-btn").classList.add("hidden");
    }
    el("item-modal").classList.remove("hidden");
    if (state.view === "seller" && state.puestoData) {
      renderSvgPolygons(
        el("seller-svg"),
        state.puestoData.imagen_width,
        state.puestoData.imagen_height,
        state.puestoData.items,
        "seller"
      );
    }
    const nameInput = el("item-nombre-input");
    nameInput.focus();
    nameInput.select();
  }

  function closeItemModal() {
    el("item-modal").classList.add("hidden");
    state.editingItemId = null;
    state.pendingBox = null;
    if (state.view === "seller" && state.puestoData) {
      renderSvgPolygons(
        el("seller-svg"),
        state.puestoData.imagen_width,
        state.puestoData.imagen_height,
        state.puestoData.items,
        "seller"
      );
    }
  }

  async function deleteSellerItem(itemId) {
    if (!itemId) return;
    try {
      await apiFetch("/api/items/" + encodeURIComponent(itemId), {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-Edit-Token": state.editToken,
        },
        body: JSON.stringify({ eliminar: true }),
      });
      if (state.editingItemId === itemId) {
        closeItemModal();
      }
      refreshSellerData();
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------------- BUYER VIEW ----------------
  function openCobroStorageKey(puestoId) {
    return "fiao_open_cobro_" + puestoId;
  }

  function saveOpenCobroId(puestoId, cobroId) {
    try {
      sessionStorage.setItem(openCobroStorageKey(puestoId), String(cobroId));
    } catch (_err) {
      // Ignore storage errors
    }
  }

  function clearOpenCobroId(puestoId) {
    try {
      if (puestoId) sessionStorage.removeItem(openCobroStorageKey(puestoId));
    } catch (_err) {
      // Ignore storage errors
    }
  }

  async function loadBuyerView(puestoId) {
    const seq = state.routeSeq;
    state.view = "buyer";
    state.puestoId = puestoId;
    state.activeFotoId = null;
    state.buyerData = null;
    state.selectedItemIds.clear();

    el("page-toldo").classList.remove("hidden");
    el("view-home").classList.add("hidden");
    el("view-seller").classList.add("hidden");
    el("view-buyer").classList.remove("hidden");
    el("buyer-items-accordion").open = false;

    await refreshBuyerData();
    if (seq !== state.routeSeq) return;

    try {
      const savedId = sessionStorage.getItem(openCobroStorageKey(puestoId));
      if (savedId) {
        const cobro = await apiFetch("/api/cobros/" + encodeURIComponent(savedId));
        if (seq !== state.routeSeq) return;
        if (!isTerminalCobroEstado(cobro.estado)) {
          openCobroModal(cobro);
        } else {
          clearOpenCobroId(puestoId);
          if (cobro.estado === "pagado") {
            await refreshBuyerData(true);
            if (seq !== state.routeSeq) return;
            showToast("¡Pago CoDi confirmado!", "ok");
          }
        }
      }
    } catch (_err) {
      clearOpenCobroId(puestoId);
    }

    if (seq !== state.routeSeq) return;
    state.buyerPollTimer = window.setInterval(() => {
      if (document.visibilityState === "hidden") return;
      refreshBuyerData(true);
    }, 4000);
  }

  async function refreshBuyerData(silent) {
    const seq = state.routeSeq;
    try {
      const data = await apiFetch("/api/puestos/" + encodeURIComponent(state.puestoId));
      if (seq !== state.routeSeq) return;
      setDemoMode(data.demo_mode);
      state.puestoData = data;

      // Drop selected items that are no longer disponible
      const availableIds = new Set(
        data.items.filter((it) => it.estado === "disponible").map((it) => it.id)
      );
      Array.from(state.selectedItemIds).forEach((id) => {
        if (!availableIds.has(id)) state.selectedItemIds.delete(id);
      });

      renderBuyerView(data);
    } catch (err) {
      if (seq !== state.routeSeq) return;
      if (!silent) showToast(err.message, "error");
    }
  }

  function renderBuyerView(data) {
    state.buyerData = data;
    state.puestoData = data;
    const fotos = getPuestoFotos(data);
    const activeFoto = resolveActiveFoto(data);
    const activeItems = filterItemsForFoto(data.items, activeFoto, fotos.length);

    el("buyer-puesto-title").textContent = data.nombre;
    renderFotosTabs(el("buyer-fotos-bar"), fotos, data.items, "buyer");

    const img = el("buyer-img");
    if (img.getAttribute("src") !== activeFoto.imagen_url) {
      img.src = activeFoto.imagen_url;
    }
    if (activeFoto.imagen_width && activeFoto.imagen_height) {
      el("buyer-stage").style.setProperty(
        "--photo-ar",
        (activeFoto.imagen_width / activeFoto.imagen_height).toFixed(4)
      );
    }

    renderSvgPolygons(
      el("buyer-svg"),
      activeFoto.imagen_width,
      activeFoto.imagen_height,
      activeItems,
      "buyer"
    );

    const disponibles = data.items.filter((i) => i.estado === "disponible").length;
    el("buyer-items-summary").textContent = disponibles + " de " + data.items.length + " disponibles";
    el("buyer-accordion-title").textContent =
      activeItems.length === 1
        ? "Ver 1 artículo"
        : "Ver los " + activeItems.length + " artículos";

    const resetBuyerBtn = el("reset-example-buyer-btn");
    if (Boolean(data.es_ejemplo) && data.items.some((i) => i.estado === "vendido")) {
      resetBuyerBtn.classList.remove("hidden");
    } else {
      resetBuyerBtn.classList.add("hidden");
    }

    const chips = el("buyer-chips-list");
    clearChildren(chips);
    activeItems.forEach((item) => {
      const btn = document.createElement("button");
      btn.type = "button";
      const isSelected = state.selectedItemIds.has(item.id);
      btn.className =
        "item-chip " +
        (item.estado !== "disponible" ? item.estado : isSelected ? "selected" : "");
      btn.disabled = item.estado !== "disponible";

      const nameSpan = document.createElement("span");
      nameSpan.className = "chip-name";
      nameSpan.textContent = item.nombre;

      const priceSpan = document.createElement("span");
      priceSpan.className = "chip-price";
      priceSpan.textContent = formatMXN(item.precio_centavos);

      const stateSpan = document.createElement("span");
      stateSpan.className = "chip-state";
      stateSpan.textContent =
        item.estado === "disponible"
          ? isSelected
            ? "✓ Elegido por ti"
            : "● ¡Apártalo!"
          : item.estado === "apartado"
          ? "◐ Apartado"
          : "✕ Ya se lo llevaron";

      btn.appendChild(nameSpan);
      btn.appendChild(priceSpan);
      btn.appendChild(stateSpan);
      btn.addEventListener("click", () => toggleBuyerItem(item));
      chips.appendChild(btn);
    });

    updateCartBar();
  }

  function toggleBuyerItem(item) {
    if (item.estado !== "disponible") return;
    if (state.selectedItemIds.has(item.id)) {
      state.selectedItemIds.delete(item.id);
    } else {
      state.selectedItemIds.add(item.id);
    }
    if (state.puestoData) {
      renderBuyerView(state.puestoData);
    }
  }

  function updateCartBar() {
    const bar = el("buyer-cart-bar");
    if (!state.puestoData || state.selectedItemIds.size === 0 || state.view !== "buyer") {
      bar.classList.add("hidden");
      return;
    }
    const selectedItems = state.puestoData.items.filter((i) => state.selectedItemIds.has(i.id));
    const totalCentavos = selectedItems.reduce((acc, it) => acc + it.precio_centavos, 0);

    el("cart-count-text").textContent =
      selectedItems.length === 1
        ? "Tu artículo: " + selectedItems[0].nombre
        : "Tus artículos (" + selectedItems.length + "): " + selectedItems.map((i) => i.nombre).join(", ");
    el("cart-visual-total").textContent = formatMXN(totalCentavos);
    el("cart-demo-note").classList.add("hidden");
    if (!state.cobroSubmitting) {
      el("pay-qr-btn").textContent = state.demoMode
        ? "Pagar $0.01 con CoDi QR (demo)"
        : "Pagar $" + (totalCentavos / 100).toFixed(2) + " con CoDi QR";
      el("pay-push-open-btn").textContent = "Push (a tu celular)";
    }
    bar.classList.remove("hidden");
  }

  async function triggerResetExamples(puestoId) {
    try {
      const resp = await apiFetch("/api/puestos/ejemplos/reset", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ puesto_id: puestoId || null }),
      });
      if (state.view === "home") {
        renderExamplePuestos(resp.puestos || []);
        showToast("Puestos de ejemplo restaurados", "ok");
      } else if (state.view === "buyer") {
        state.selectedItemIds.clear();
        await refreshBuyerData(true);
        showToast("Puesto de ejemplo restaurado", "ok");
      }
    } catch (err) {
      showToast(err.message, "error");
    }
  }

  // ---------------- CHECKOUT & POLLING ----------------
  async function startCobro(metodo, telefono) {
    if (state.cobroSubmitting) return;
    const itemIds = Array.from(state.selectedItemIds);
    if (!itemIds.length) {
      showToast("Selecciona al menos un artículo", "error");
      return;
    }

    const payQrBtn = el("pay-qr-btn");
    const payPushBtn = el("pay-push-open-btn");
    const pushSubmitBtn = el("push-submit-btn");
    state.cobroSubmitting = true;
    payQrBtn.disabled = true;
    payPushBtn.disabled = true;
    pushSubmitBtn.disabled = true;
    if (metodo === "qr") {
      payQrBtn.textContent = "Generando cobro...";
    } else {
      payPushBtn.textContent = "Enviando...";
      pushSubmitBtn.textContent = "Enviando...";
    }

    try {
      const cobro = await apiFetch("/api/cobros", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          puesto_id: state.puestoId,
          item_ids: itemIds,
          metodo,
          telefono: telefono || null,
        }),
      });
      state.selectedItemIds.clear();
      openCobroModal(cobro);
      refreshBuyerData(true);
    } catch (err) {
      showToast(err.message, "error");
      refreshBuyerData(true);
    } finally {
      state.cobroSubmitting = false;
      payQrBtn.disabled = false;
      payPushBtn.disabled = false;
      pushSubmitBtn.disabled = false;
      payQrBtn.textContent = state.demoMode
        ? "Pagar $0.01 con CoDi QR (demo)"
        : "Pagar con CoDi QR";
      payPushBtn.textContent = "Push (a tu celular)";
      pushSubmitBtn.textContent = "Enviar mensaje de cobro CoDi";
    }
  }

  function isTerminalCobroEstado(estado) {
    return ["pagado", "expirado", "conflicto", "fallido"].includes(estado);
  }

  function stopCobroTimers() {
    if (state.cobroPollTimer) {
      window.clearInterval(state.cobroPollTimer);
      state.cobroPollTimer = null;
    }
    if (state.cobroCountdownTimer) {
      window.clearInterval(state.cobroCountdownTimer);
      state.cobroCountdownTimer = null;
    }
  }

  function openCobroModal(cobro) {
    stopCobroTimers();
    state.activeCobro = cobro;
    state.cobroPaidTimestamp = null;
    el("cobro-modal").classList.remove("hidden");
    renderCobroModal(cobro);

    if (!isTerminalCobroEstado(cobro.estado)) {
      saveOpenCobroId(state.puestoId, cobro.id);
      state.cobroPollTimer = window.setInterval(pollActiveCobro, 2000);
      state.cobroCountdownTimer = window.setInterval(updateCobroCountdown, 1000);
    } else {
      clearOpenCobroId(state.puestoId);
    }
  }

  function closeCobroModal() {
    stopCobroTimers();
    clearOpenCobroId(state.puestoId);
    state.activeCobro = null;
    state.cobroPaidTimestamp = null;
    el("cobro-modal").classList.add("hidden");
    if (state.view === "buyer") refreshBuyerData(true);
  }

  function updateCobroCountdown() {
    const cobro = state.activeCobro;
    if (!cobro || isTerminalCobroEstado(cobro.estado)) {
      el("cobro-countdown-label").textContent = "";
      return;
    }
    const nowSec = Math.floor(Date.now() / 1000);
    const remaining = Math.max(0, cobro.expira_en - nowSec);
    const mins = String(Math.floor(remaining / 60)).padStart(2, "0");
    const secs = String(remaining % 60).padStart(2, "0");
    el("cobro-countdown-label").textContent = "Vence en " + mins + ":" + secs;
  }

  function renderCobroModal(cobro) {
    const isPaid = cobro.estado === "pagado";
    const isPending = !isTerminalCobroEstado(cobro.estado);
    const isDemoCharge = cobro.monto_cobrado_centavos !== cobro.monto_visual_centavos;
    const itemList = Array.isArray(cobro.items) ? cobro.items : [];
    const names = itemList.map((i) => i.nombre).join(", ");
    const puestoNombre = (state.puestoData && state.puestoData.nombre) || "";

    const modalHead = el("cobro-modal-head");
    const modalTitle = el("cobro-modal-title");
    const activeView = el("cobro-active-view");
    const successView = el("cobro-success-view");

    modalTitle.textContent = "Paga con CoDi";
    el("cobro-ref-label").textContent = "Ref #" + cobro.num_ref;

    const puestoNameEl = el("cobro-puesto-name");
    puestoNameEl.textContent = puestoNombre;

    if (isPaid) {
      activeView.classList.add("hidden");
      successView.classList.remove("hidden");
      modalTitle.classList.add("hidden");
      modalHead.classList.add("is-paid");

      el("cobro-receipt-item-label").textContent = itemList.length > 1 ? "Artículos" : "Artículo";
      el("cobro-receipt-items").textContent = names;

      const puestoRow = el("cobro-receipt-puesto-row");
      if (puestoNombre) {
        puestoRow.classList.remove("hidden");
        el("cobro-receipt-puesto").textContent = puestoNombre;
      } else {
        puestoRow.classList.add("hidden");
        el("cobro-receipt-puesto").textContent = "";
      }

      el("cobro-receipt-amount").textContent =
        formatMXN(cobro.monto_cobrado_centavos) + (isDemoCharge ? " (demo)" : "");

      const rawPaid = cobro.date_paid || cobro.paid_at;
      const paidDate = rawPaid
        ? new Date(Number(rawPaid) * 1000)
        : state.cobroPaidTimestamp || (state.cobroPaidTimestamp = new Date());
      el("cobro-receipt-date").textContent = new Intl.DateTimeFormat("es-MX", {
        dateStyle: "medium",
        timeStyle: "short",
      }).format(paidDate);

      const trackingVal = cobro.tracking_key || cobro.clave_rastreo || "";
      const trackingRow = el("cobro-receipt-tracking-row");
      if (trackingVal) {
        trackingRow.classList.remove("hidden");
        el("cobro-receipt-tracking").textContent = String(trackingVal);
      } else {
        trackingRow.classList.add("hidden");
        el("cobro-receipt-tracking").textContent = "";
      }

      el("cobro-receipt-ref").textContent = "Ref #" + cobro.num_ref;
      updateCobroCountdown();
      return;
    }

    activeView.classList.remove("hidden");
    successView.classList.add("hidden");
    modalTitle.classList.remove("hidden");
    modalHead.classList.remove("is-paid");

    const amountsEl = el("cobro-amounts");
    clearChildren(amountsEl);
    const heroAmount = document.createElement("div");
    heroAmount.className = "cobro-amount-hero";
    heroAmount.textContent = formatMXN(cobro.monto_cobrado_centavos);
    amountsEl.appendChild(heroAmount);

    if (isDemoCharge) {
      const demoLine = document.createElement("div");
      demoLine.className = "cobro-amount-demo";
      const visualPesos = "$" + (cobro.monto_visual_centavos / 100).toFixed(2);
      const subject = itemList.length > 1 ? "estos artículos cuestan " : "este artículo cuesta ";
      const chargeCopy =
        cobro.monto_cobrado_centavos === 1
          ? "Hoy se cobra solo 1 centavo."
          : "Hoy se cobra " + formatMXN(cobro.monto_cobrado_centavos) + ".";
      demoLine.textContent = "Modo demo: " + subject + visualPesos + ". " + chargeCopy;
      amountsEl.appendChild(demoLine);
    }

    const banner = el("cobro-status-banner");
    const statusRow = el("cobro-status-row");
    if (isPending) {
      banner.classList.add("hidden");
      statusRow.classList.remove("hidden");
      el("cobro-status-text").textContent = "Esperando tu pago…";
    } else {
      statusRow.classList.add("hidden");
      banner.classList.remove("hidden");
      if (cobro.estado === "expirado") {
        banner.textContent = "Cobro expirado · Los artículos volvieron a estar disponibles";
      } else {
        banner.textContent = "Cobro finalizado con estado: " + cobro.estado.toUpperCase();
      }
      banner.className = "cobro-banner cobro-error";
    }

    const qrBox = el("cobro-qr-container");
    const qrActions = el("cobro-qr-actions");
    const pushBox = el("cobro-push-container");
    if (cobro.metodo === "qr" && cobro.qr_string && isPending) {
      qrBox.classList.remove("hidden");
      qrActions.classList.remove("hidden");
      pushBox.classList.add("hidden");
      renderQrToCanvas(el("cobro-qr-canvas"), cobro.qr_string, 240);
    } else if (cobro.metodo === "pn" && isPending) {
      qrBox.classList.add("hidden");
      qrActions.classList.add("hidden");
      pushBox.classList.remove("hidden");
    } else {
      qrBox.classList.add("hidden");
      qrActions.classList.add("hidden");
      pushBox.classList.add("hidden");
    }

    const itemsSummary = el("cobro-items-summary");
    clearChildren(itemsSummary);
    itemsSummary.textContent =
      names && puestoNombre ? names + " · " + puestoNombre : names || puestoNombre;

    updateCobroCountdown();
  }

  async function pollActiveCobro() {
    if (!state.activeCobro || document.visibilityState === "hidden") return;
    const cobroId = state.activeCobro.id;
    const seq = state.routeSeq;
    try {
      const updated = await apiFetch("/api/cobros/" + encodeURIComponent(cobroId));
      if (seq !== state.routeSeq || !state.activeCobro || state.activeCobro.id !== cobroId) return;
      state.activeCobro = updated;
      renderCobroModal(updated);

      if (isTerminalCobroEstado(updated.estado)) {
        stopCobroTimers();
        clearOpenCobroId(state.puestoId);
        refreshBuyerData(true);
        if (updated.estado === "pagado") {
          showToast("¡Pago CoDi confirmado!", "ok");
        }
      }
    } catch (_err) {
      // Retry on next tick unless terminal
    }
  }

  // ---------------- ROUTER & EVENT WIRING ----------------
  function routeCurrentUrl() {
    stopAllTimers();
    state.routeSeq += 1;
    state.uploadingFoto = false;
    const path = window.location.pathname;
    const params = new URLSearchParams(window.location.search);

    if (path.startsWith("/v/")) {
      const puestoId = decodeURIComponent(path.slice(3).split("/")[0]);
      const token = params.get("token") || "";
      loadSellerView(puestoId, token);
      return;
    }

    if (path.startsWith("/p/")) {
      const puestoId = decodeURIComponent(path.slice(3).split("/")[0]);
      loadBuyerView(puestoId);
      return;
    }

    loadHomeView();
  }

  function bindEvents() {
    el("nav-home").addEventListener("click", (ev) => {
      ev.preventDefault();
      navigateTo("/");
    });
    el("seller-back-home").addEventListener("click", (ev) => {
      ev.preventDefault();
      navigateTo("/");
    });
    el("buyer-back-home").addEventListener("click", (ev) => {
      ev.preventDefault();
      navigateTo("/");
    });

    el("hero-try-examples-btn").addEventListener("click", () => {
      const target = el("ejemplos-section");
      if (target) target.scrollIntoView({ behavior: "auto", block: "start" });
    });

    el("hero-create-btn").addEventListener("click", () => {
      const target = el("crear-puesto-section");
      if (target) target.scrollIntoView({ behavior: "auto", block: "start" });
    });

    el("puesto-foto-input").addEventListener("change", (ev) => {
      const file = ev.target.files && ev.target.files[0];
      updateFotoDropzonePreview(file || null);
    });

    el("create-puesto-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const fileInput = el("puesto-foto-input");
      const file = fileInput.files && fileInput.files[0];
      if (!file) {
        showToast("Selecciona una foto primero", "error");
        return;
      }
      if (file.size > 10 * 1024 * 1024) {
        showToast("La imagen supera los 10 MB permitidos", "error");
        return;
      }

      const btn = el("create-puesto-btn");
      btn.disabled = true;
      btn.textContent = "Segmentando foto...";
      try {
        const fd = new FormData();
        fd.append("imagen", file);
        fd.append("nombre", el("puesto-nombre-input").value.trim() || "Mi Puesto de Bazar");
        const created = await apiFetch("/api/puestos", { method: "POST", body: fd });
        saveMyPuesto(created.id, created.nombre, created.edit_token);
        fileInput.value = "";
        updateFotoDropzonePreview(null);
        navigateTo("/v/" + encodeURIComponent(created.id) + "?token=" + encodeURIComponent(created.edit_token));
        const detectedCount = (created.items || []).length;
        if (detectedCount >= 3) {
          showToast(
            "IA detectó " + detectedCount + " artículos. Toca cada uno para ajustar nombre y precio; si faltó alguno, usa '+ Dibujar caja'.",
            "ok"
          );
        } else if (detectedCount > 0) {
          showToast(
            "IA detectó solo " + detectedCount + ". Marca los demás con '+ Dibujar caja' (tip: separa los artículos y toma la foto desde arriba).",
            "ok"
          );
        } else {
          showToast(
            "La IA no reconoció artículos en esta foto. Márcalos con '+ Dibujar caja (4 vértices)'; con buena luz y artículos separados detecta más.",
            "ok"
          );
        }
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        btn.disabled = false;
        btn.textContent = "Crear puesto en 1 foto";
      }
    });

    el("toggle-draw-btn").addEventListener("click", () => {
      state.drawMode = !state.drawMode;
      updateDrawModeUI();
    });

    el("seller-add-foto-btn").addEventListener("click", () => {
      el("seller-add-foto-input").click();
    });

    el("seller-add-foto-input").addEventListener("change", async (ev) => {
      if (state.uploadingFoto) return;
      const input = ev.target;
      const file = input.files && input.files[0];
      if (!file) return;
      if (file.size > 10 * 1024 * 1024) {
        showToast("La imagen supera los 10 MB permitidos", "error");
        input.value = "";
        return;
      }

      const seq = state.routeSeq;
      const btn = el("seller-add-foto-btn");
      state.uploadingFoto = true;
      btn.disabled = true;
      btn.textContent = "Subiendo foto...";
      try {
        const fd = new FormData();
        fd.append("imagen", file);
        const added = await apiFetch(
          "/api/puestos/" + encodeURIComponent(state.puestoId) + "/fotos",
          {
            method: "POST",
            headers: { "X-Edit-Token": state.editToken },
            body: fd,
          }
        );
        if (seq !== state.routeSeq) return;
        state.activeFotoId = added.foto ? added.foto.id : state.activeFotoId;
        state.uploadingFoto = false;
        await refreshSellerData();
        if (seq !== state.routeSeq) return;
        const detectedCount = (added.items || []).length;
        if (detectedCount > 0) {
          showToast(
            "Foto agregada: IA detectó " + detectedCount + " artículos nuevos.",
            "ok"
          );
        } else {
          showToast(
            "Foto agregada. Usa '+ Dibujar caja (4 vértices)' para marcar los artículos en esta foto.",
            "ok"
          );
        }
      } catch (err) {
        if (seq === state.routeSeq) showToast(err.message, "error");
      } finally {
        state.uploadingFoto = false;
        input.value = "";
        btn.disabled = false;
        btn.textContent = "+ Agregar otra foto";
        if (seq === state.routeSeq && state.sellerData) renderSellerView(state.sellerData);
      }
    });

    el("publish-puesto-btn").addEventListener("click", async () => {
      try {
        await apiFetch(
          "/api/puestos/" + encodeURIComponent(state.puestoId),
          {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
              "X-Edit-Token": state.editToken,
            },
            body: JSON.stringify({ publicado: true }),
          }
        );
        showToast("Puesto publicado y listo para cobrar", "ok");
        refreshSellerData();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("seller-preview-link").addEventListener("click", (ev) => {
      ev.preventDefault();
      navigateTo("/p/" + encodeURIComponent(state.puestoId));
    });

    el("copy-share-url-btn").addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(el("share-url-input").value);
        showToast("Enlace copiado", "ok");
      } catch (_err) {
        el("share-url-input").select();
      }
    });

    el("save-puesto-qr-btn").addEventListener("click", () => {
      downloadCanvasPng(el("puesto-qr-canvas"), "fiao-puesto-" + state.puestoId + ".png");
    });

    el("save-cobro-qr-btn").addEventListener("click", () => {
      const ref = state.activeCobro ? state.activeCobro.num_ref : "codi";
      downloadCanvasPng(el("cobro-qr-canvas"), "fiao-codi-ref-" + ref + ".png");
    });

    el("item-modal-close").addEventListener("click", closeItemModal);
    el("item-modal-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const nombre = el("item-nombre-input").value.trim();
      const precioNum = Number(el("item-precio-input").value);
      const precioCentavos = Math.round(precioNum * 100);
      if (!nombre || !Number.isFinite(precioCentavos) || precioCentavos < 1 || precioCentavos > 800000) {
        showToast("Ingresa nombre y precio entre $0.01 y $8,000.00 MXN", "error");
        return;
      }

      try {
        if (state.editingItemId) {
          await apiFetch("/api/items/" + encodeURIComponent(state.editingItemId), {
            method: "PUT",
            headers: {
              "Content-Type": "application/json",
              "X-Edit-Token": state.editToken,
            },
            body: JSON.stringify({ nombre, precio_centavos: precioCentavos }),
          });
        } else if (state.pendingBox) {
          await apiFetch("/api/puestos/" + encodeURIComponent(state.puestoId) + "/items", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-Edit-Token": state.editToken,
            },
            body: JSON.stringify({
              nombre,
              precio_centavos: precioCentavos,
              box: state.pendingBox,
              foto_id: state.puestoData ? state.puestoData.active_foto_id : state.activeFotoId,
            }),
          });
        }
        closeItemModal();
        refreshSellerData();
      } catch (err) {
        showToast(err.message, "error");
      }
    });

    el("item-delete-btn").addEventListener("click", () => {
      deleteSellerItem(state.editingItemId);
    });

    el("pay-qr-btn").addEventListener("click", () => startCobro("qr", null));
    el("pay-push-open-btn").addEventListener("click", () => {
      el("push-phone-input").value = "";
      el("push-modal").classList.remove("hidden");
      el("push-phone-input").focus();
    });
    el("push-modal-close").addEventListener("click", () => {
      el("push-phone-input").value = "";
      el("push-modal").classList.add("hidden");
    });

    el("push-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const phoneInput = el("push-phone-input");
      const phone = phoneInput.value.replace(/\D+/g, "");
      if (!/^\d{10}$/.test(phone)) {
        showToast("El celular debe tener exactamente 10 dígitos", "error");
        return;
      }
      phoneInput.value = "";
      el("push-modal").classList.add("hidden");
      await startCobro("pn", phone);
    });

    el("cobro-modal-close").addEventListener("click", closeCobroModal);
    el("cobro-back-puesto-btn").addEventListener("click", closeCobroModal);
    el("cobro-switch-push-btn").addEventListener("click", () => {
      if (state.selectedItemIds.size > 0) {
        closeCobroModal();
        el("push-phone-input").value = "";
        el("push-modal").classList.remove("hidden");
        el("push-phone-input").focus();
      } else {
        showToast(
          "Tu artículo ya tiene un QR activo. Guarda este QR para pagarlo desde tu banco, o selecciona otro artículo para pagar con Push.",
          "ok"
        );
      }
    });
    el("reset-examples-home-btn").addEventListener("click", () => triggerResetExamples(null));
    el("reset-example-buyer-btn").addEventListener("click", () => triggerResetExamples(state.puestoId));

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") {
        if (state.activeCobro && !isTerminalCobroEstado(state.activeCobro.estado)) {
          pollActiveCobro();
        }
        if (state.view === "seller") refreshSellerData(true);
        if (state.view === "buyer") refreshBuyerData(true);
      }
    });

    window.addEventListener("popstate", routeCurrentUrl);
    setupSellerDrawing();
  }

  document.addEventListener("DOMContentLoaded", () => {
    bindEvents();
    routeCurrentUrl();
  });
})();
