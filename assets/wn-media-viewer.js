/**
 * <wn-media-viewer> — Reusable Wavenumber pan/zoom/copy modal Web Component
 * for documentation images and vector SVGs.
 *
 * Uses true SVG `viewBox` zooming/panning for inline vector SVGs so deep zoom
 * (up to 40x) stays 100% razor-sharp with zero GPU-layer pixelation, falling
 * back cleanly to CSS transforms for raster images.
 *
 * Zero dependencies, Shadow-DOM encapsulated so it can be shared across any
 * Wavenumber documentation site.
 */
(function () {
  "use strict";

  var MIN_SCALE = 0.25;
  var MAX_SCALE = 40;

  var TEMPLATE = document.createElement("template");
  TEMPLATE.innerHTML = [
    "<style>",
    ":host{position:fixed;inset:0;z-index:1200;display:flex;flex-direction:column;font-family:ui-monospace,SFMono-Regular,Consolas,monospace;color:#f1f5f9;background:rgba(9,13,20,0.92);backdrop-filter:blur(6px);}",
    ":host([hidden]){display:none;}",
    ".bar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 14px;background:#0f172a;border-bottom:1px solid #334155;font-size:12.5px;flex-shrink:0;}",
    ".title-wrap{display:flex;align-items:center;gap:8px;min-width:0;}",
    ".badge{font-size:10.5px;font-weight:700;letter-spacing:0.05em;text-transform:uppercase;padding:2px 6px;border-radius:4px;background:rgba(245,158,11,0.16);color:#fbbf24;border:1px solid rgba(245,158,11,0.35);flex-shrink:0;}",
    ".title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:#cbd5e1;}",
    ".controls{display:flex;align-items:center;gap:6px;flex-shrink:0;flex-wrap:wrap;}",
    ".sep{width:1px;height:18px;background:#334155;margin:0 2px;}",
    "button,a.btn{display:inline-flex;align-items:center;justify-content:center;gap:4px;height:28px;padding:0 9px;border:1px solid #334155;border-radius:5px;background:#1e293b;color:#f1f5f9;font:inherit;font-size:12px;text-decoration:none;cursor:pointer;transition:border-color 120ms,color 120ms,background 120ms;}",
    "button:hover,a.btn:hover{border-color:#f59e0b;color:#fde68a;background:#263449;}",
    "button[data-active='true']{border-color:#f59e0b;background:rgba(245,158,11,0.18);color:#fde68a;}",
    "button.close{border-color:#475569;}",
    "button.close:hover{border-color:#ef4444;color:#fecaca;background:rgba(239,68,68,0.16);}",
    ".stage{position:relative;flex:1 1 auto;overflow:hidden;display:flex;align-items:center;justify-content:center;cursor:grab;user-select:none;touch-action:none;}",
    ".stage[data-dragging='true']{cursor:grabbing;}",
    ".viewport{position:relative;display:flex;align-items:center;justify-content:center;transform-origin:center center;}",
    ".frame{display:flex;align-items:center;justify-content:center;padding:12px;border-radius:6px;border:1px solid rgba(148,163,184,0.28);box-shadow:0 20px 56px rgba(0,0,0,0.58);transition:background 140ms;}",
    ".stage[data-bg='light'] .frame{background:#ffffff;}",
    ".stage[data-bg='grid'] .frame{background-color:#f8fafc;background-image:linear-gradient(45deg,#e2e8f0 25%,transparent 25%),linear-gradient(-45deg,#e2e8f0 25%,transparent 25%),linear-gradient(45deg,transparent 75%,#e2e8f0 75%),linear-gradient(-45deg,transparent 75%,#e2e8f0 75%);background-size:16px 16px;background-position:0 0,0 8px,8px -8px,-8px 0;}",
    ".stage[data-bg='dark'] .frame{background:#0b111c;}",
    ".stage[data-bg='dark'][data-ink='mono'] .frame img,.stage[data-bg='dark'][data-ink='mono'] .frame svg{filter:invert(0.92) hue-rotate(180deg);}",
    ".frame img{display:block;max-width:88vw;max-height:78vh;width:auto;height:auto;pointer-events:none;}",
    ".frame svg{display:block;width:min(90vw,1360px);height:min(80vh,900px);pointer-events:none;}",
    ".hint{position:absolute;bottom:12px;left:50%;transform:translateX(-50%);padding:4px 10px;border-radius:999px;background:rgba(15,23,42,0.82);border:1px solid #334155;color:#94a3b8;font-size:11px;pointer-events:none;white-space:nowrap;}",
    "</style>",
    "<div class='bar'>",
    "  <div class='title-wrap'>",
    "    <span class='badge' id='kind-badge'>SVG</span>",
    "    <span class='title' id='title'></span>",
    "  </div>",
    "  <div class='controls'>",
    "    <button type='button' id='zoom-out' title='Zoom out (-)'>&minus;</button>",
    "    <button type='button' id='zoom-reset' title='Reset zoom (0)'>100%</button>",
    "    <button type='button' id='zoom-in' title='Zoom in (+)'>+</button>",
    "    <span class='sep'></span>",
    "    <button type='button' data-bg-btn='light' data-active='true' title='White backdrop'>Light</button>",
    "    <button type='button' data-bg-btn='grid' title='Checkerboard backdrop'>Grid</button>",
    "    <button type='button' data-bg-btn='dark' title='Dark backdrop'>Dark</button>",
    "    <span class='sep'></span>",
    "    <button type='button' id='copy-btn' title='Copy SVG/image to clipboard'>Copy</button>",
    "    <a class='btn' id='open-link' target='_blank' rel='noopener' title='Open raw asset in new tab'>Open &nearr;</a>",
    "    <button type='button' class='close' id='close-btn' title='Close (Esc)'>&times; Close</button>",
    "  </div>",
    "</div>",
    "<div class='stage' id='stage' data-bg='light'>",
    "  <div class='viewport' id='viewport'><div class='frame' id='frame'></div></div>",
    "  <div class='hint'>Scroll to zoom at cursor (crisp vector) &middot; Drag to pan &middot; Double-click to zoom &middot; Esc to close</div>",
    "</div>",
  ].join("");

  function parseViewBox(str) {
    if (!str) return null;
    var parts = str
      .trim()
      .split(/[\s,]+/)
      .map(parseFloat);
    if (parts.length !== 4 || parts.some(isNaN) || parts[2] <= 0 || parts[3] <= 0) {
      return null;
    }
    return { x: parts[0], y: parts[1], w: parts[2], h: parts[3] };
  }

  class WnMediaViewer extends HTMLElement {
    constructor() {
      super();
      this._shadow = this.attachShadow({ mode: "open" });
      this._shadow.appendChild(TEMPLATE.content.cloneNode(true));

      this._stage = this._shadow.getElementById("stage");
      this._viewport = this._shadow.getElementById("viewport");
      this._frame = this._shadow.getElementById("frame");
      this._titleEl = this._shadow.getElementById("title");
      this._badgeEl = this._shadow.getElementById("kind-badge");
      this._resetBtn = this._shadow.getElementById("zoom-reset");
      this._copyBtn = this._shadow.getElementById("copy-btn");
      this._openLink = this._shadow.getElementById("open-link");

      this._scale = 1;
      this._panX = 0;
      this._panY = 0;
      this._svgEl = null;
      this._origVb = null;
      this._vb = null;
      this._dragging = false;
      this._dragMoved = false;
      this._startX = 0;
      this._startY = 0;
      this._dragStartVbX = 0;
      this._dragStartVbY = 0;
      this._currentSrc = "";
      this._currentSvgText = "";
      this._openToken = 0;
      this._initialized = false;

      this._bindEvents();
    }

    connectedCallback() {
      if (!this._initialized) {
        this._initialized = true;
        this.hidden = true;
        this.setAttribute("role", "dialog");
        this.setAttribute("aria-modal", "true");
      }
    }

    _bindEvents() {
      var self = this;

      this._shadow.getElementById("zoom-in").addEventListener("click", function () {
        self._zoomAtCenter(self._scale * 1.45);
      });
      this._shadow.getElementById("zoom-out").addEventListener("click", function () {
        self._zoomAtCenter(self._scale / 1.45);
      });
      this._resetBtn.addEventListener("click", function () {
        self.resetView();
      });
      this._shadow.getElementById("close-btn").addEventListener("click", function () {
        self.close();
      });
      this._copyBtn.addEventListener("click", function () {
        self._copyAsset();
      });

      this._shadow.querySelectorAll("[data-bg-btn]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          self._setBackdrop(btn.getAttribute("data-bg-btn"));
        });
      });

      // Cursor-anchored wheel zoom (true SVG viewBox zoom when inline SVG is active)
      this._stage.addEventListener(
        "wheel",
        function (ev) {
          ev.preventDefault();
          var factor = ev.deltaY < 0 ? 1.22 : 1 / 1.22;
          self._zoomAtPoint(self._scale * factor, ev.clientX, ev.clientY);
        },
        { passive: false }
      );

      // Double-click toggles Fit <-> 350% anchored at pointer
      this._stage.addEventListener("dblclick", function (ev) {
        if (self._scale > 1.15) {
          self.resetView();
        } else {
          self._zoomAtPoint(3.5, ev.clientX, ev.clientY);
        }
      });

      // Pointer drag to pan
      this._stage.addEventListener("pointerdown", function (ev) {
        if (ev.button !== 0) return;
        self._dragging = true;
        self._dragMoved = false;
        self._startX = ev.clientX;
        self._startY = ev.clientY;
        if (self._svgEl && self._vb) {
          self._dragStartVbX = self._vb.x;
          self._dragStartVbY = self._vb.y;
        } else {
          self._dragStartVbX = self._panX;
          self._dragStartVbY = self._panY;
        }
        self._stage.setAttribute("data-dragging", "true");
        try {
          self._stage.setPointerCapture(ev.pointerId);
        } catch (e) {}
      });

      this._stage.addEventListener("pointermove", function (ev) {
        if (!self._dragging) return;
        var dx = ev.clientX - self._startX;
        var dy = ev.clientY - self._startY;
        if (Math.hypot(dx, dy) > 2) {
          self._dragMoved = true;
        }
        if (self._svgEl && self._vb) {
          var ctm = self._svgEl.getScreenCTM();
          if (ctm && ctm.a && ctm.d) {
            self._vb.x = self._dragStartVbX - dx / ctm.a;
            self._vb.y = self._dragStartVbY - dy / ctm.d;
            self._applyTransform();
          }
        } else {
          self._panX = self._dragStartVbX + dx;
          self._panY = self._dragStartVbY + dy;
          self._applyTransform();
        }
      });

      function endDrag(ev) {
        if (!self._dragging) return;
        self._dragging = false;
        self._stage.setAttribute("data-dragging", "false");
        try {
          self._stage.releasePointerCapture(ev.pointerId);
        } catch (e) {}
      }
      this._stage.addEventListener("pointerup", endDrag);
      this._stage.addEventListener("pointercancel", endDrag);

      this._stage.addEventListener("click", function (ev) {
        if (ev.target === self._stage && !self._dragMoved && self._scale <= 1.05) {
          self.close();
        }
      });

      this._onKeyDown = function (ev) {
        if (self.hidden) return;
        if (ev.ctrlKey || ev.metaKey || ev.altKey) return;
        var active = document.activeElement;
        if (
          active &&
          (active.tagName === "INPUT" ||
            active.tagName === "TEXTAREA" ||
            active.tagName === "SELECT" ||
            active.isContentEditable)
        ) {
          return;
        }
        if (ev.key === "Escape") {
          self.close();
        } else if (ev.key === "+" || ev.key === "=") {
          ev.preventDefault();
          self._zoomAtCenter(self._scale * 1.4);
        } else if (ev.key === "-" || ev.key === "_") {
          ev.preventDefault();
          self._zoomAtCenter(self._scale / 1.4);
        } else if (ev.key === "0") {
          ev.preventDefault();
          self.resetView();
        }
      };
      document.addEventListener("keydown", this._onKeyDown);
    }

    _clientToSvg(clientX, clientY) {
      if (!this._svgEl) return null;
      var ctm = this._svgEl.getScreenCTM();
      if (!ctm || !ctm.a || !ctm.d) return null;
      return {
        x: (clientX - ctm.e) / ctm.a,
        y: (clientY - ctm.f) / ctm.d,
      };
    }

    _applyTransform() {
      if (this._svgEl && this._vb) {
        this._viewport.style.transform = "";
        this._svgEl.setAttribute(
          "viewBox",
          this._vb.x.toFixed(4) +
            " " +
            this._vb.y.toFixed(4) +
            " " +
            this._vb.w.toFixed(4) +
            " " +
            this._vb.h.toFixed(4)
        );
      } else {
        this._viewport.style.transform =
          "translate(" +
          this._panX.toFixed(1) +
          "px, " +
          this._panY.toFixed(1) +
          "px) scale(" +
          this._scale.toFixed(4) +
          ")";
      }
      this._resetBtn.textContent = Math.round(this._scale * 100) + "%";
    }

    _zoomAtPoint(nextScale, clientX, clientY) {
      var clamped = Math.max(MIN_SCALE, Math.min(MAX_SCALE, nextScale));
      if (clamped === this._scale) return;

      if (this._svgEl && this._origVb && this._vb) {
        var pt = this._clientToSvg(clientX, clientY);
        var anchorX = pt ? pt.x : this._vb.x + this._vb.w * 0.5;
        var anchorY = pt ? pt.y : this._vb.y + this._vb.h * 0.5;
        var fracX = (anchorX - this._vb.x) / this._vb.w;
        var fracY = (anchorY - this._vb.y) / this._vb.h;
        var newW = this._origVb.w / clamped;
        var newH = this._origVb.h / clamped;
        this._vb.x = anchorX - fracX * newW;
        this._vb.y = anchorY - fracY * newH;
        this._vb.w = newW;
        this._vb.h = newH;
        this._scale = clamped;
        this._applyTransform();
        return;
      }

      var rect = this._stage.getBoundingClientRect();
      var cx = clientX - (rect.left + rect.width * 0.5);
      var cy = clientY - (rect.top + rect.height * 0.5);
      var ratio = clamped / this._scale;
      this._panX = cx - (cx - this._panX) * ratio;
      this._panY = cy - (cy - this._panY) * ratio;
      this._scale = clamped;
      this._applyTransform();
    }

    _zoomAtCenter(nextScale) {
      var rect = this._stage.getBoundingClientRect();
      this._zoomAtPoint(
        nextScale,
        rect.left + rect.width * 0.5,
        rect.top + rect.height * 0.5
      );
    }

    resetView() {
      this._scale = 1;
      this._panX = 0;
      this._panY = 0;
      if (this._origVb) {
        this._vb = {
          x: this._origVb.x,
          y: this._origVb.y,
          w: this._origVb.w,
          h: this._origVb.h,
        };
      }
      this._applyTransform();
    }

    _mountInlineSvg(svgEl) {
      var vb = parseViewBox(svgEl.getAttribute("viewBox"));
      if (!vb) {
        var wAttr = svgEl.getAttribute("width") || "";
        var hAttr = svgEl.getAttribute("height") || "";
        var w = parseFloat(wAttr);
        var h = parseFloat(hAttr);
        if (w > 0 && h > 0 && !/%/.test(wAttr) && !/%/.test(hAttr)) {
          vb = { x: 0, y: 0, w: w, h: h };
        } else {
          return false;
        }
      }
      svgEl.removeAttribute("width");
      svgEl.removeAttribute("height");
      svgEl.setAttribute("preserveAspectRatio", "xMidYMid meet");
      this._frame.innerHTML = "";
      var imported = document.importNode(svgEl, true);
      this._frame.appendChild(imported);
      this._svgEl = imported;
      this._origVb = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
      this._vb = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
      this._scale = 1;
      this._applyTransform();
      return true;
    }

    _setBackdrop(bg) {
      var mode = bg === "dark" || bg === "grid" ? bg : "light";
      this._stage.setAttribute("data-bg", mode);
      this._shadow.querySelectorAll("[data-bg-btn]").forEach(function (btn) {
        btn.setAttribute(
          "data-active",
          btn.getAttribute("data-bg-btn") === mode ? "true" : "false"
        );
      });
    }

    open(target) {
      var self = this;
      var token = ++this._openToken;
      this._currentSvgText = "";
      this._svgEl = null;
      this._origVb = null;
      this._vb = null;
      this._frame.innerHTML = "";
      this.resetView();

      var svgFrame = target && target.closest ? target.closest(".mk-svg-frame") : null;
      if (svgFrame) {
        this._setBackdrop(
          svgFrame.getAttribute("data-canvas") === "dark" ? "dark" : "light"
        );
        this._stage.setAttribute(
          "data-ink",
          svgFrame.getAttribute("data-svg-ink") || "color"
        );
      } else {
        this._setBackdrop("light");
        this._stage.setAttribute("data-ink", "color");
      }

      if (target && target.tagName && target.tagName.toLowerCase() === "svg") {
        var clone = target.cloneNode(true);
        var title =
          target.getAttribute("aria-label") ||
          target.getAttribute("data-title") ||
          "Inline SVG";
        this._currentSrc = "";
        this._currentSvgText = new XMLSerializer().serializeToString(clone);
        this._badgeEl.textContent = "SVG";
        this._titleEl.textContent = title;
        this._openLink.style.display = "none";
        this.hidden = false;
        if (!this._mountInlineSvg(clone)) {
          this._frame.appendChild(clone);
        }
        return;
      }

      var src = (target && target.getAttribute("src")) || "";
      var alt = (target && target.getAttribute("alt")) || src;
      var isSvg = /\.svg(?:$|[?#])/i.test(src);
      this._currentSrc = src;
      this._badgeEl.textContent = isSvg ? "SVG" : "IMG";
      this._titleEl.textContent = alt;
      this._openLink.setAttribute("href", src);
      this._openLink.style.display = src ? "" : "none";

      var fallbackImg = document.createElement("img");
      fallbackImg.src = src;
      fallbackImg.alt = alt;
      this._frame.appendChild(fallbackImg);
      this.hidden = false;

      // Upgrade .svg assets to live inline vector DOM with true viewBox zooming
      // so 4000% zoom stays 100% razor-sharp!
      if (isSvg && src && window.location.protocol !== "file:") {
        fetch(src)
          .then(function (resp) {
            return resp.ok ? resp.text() : null;
          })
          .then(function (svgText) {
            if (!svgText || token !== self._openToken) return;
            var parser = new DOMParser();
            var doc = parser.parseFromString(svgText, "image/svg+xml");
            if (doc.querySelector("parsererror")) return;
            var svgEl = doc.documentElement;
            if (!svgEl || svgEl.tagName.toLowerCase() !== "svg") return;
            self._currentSvgText = svgText;
            self._mountInlineSvg(svgEl);
          })
          .catch(function () {
            /* Keep fallback <img> cleanly */
          });
      }
    }

    close() {
      if (this.hidden) return;
      this.hidden = true;
      this._dragging = false;
      this._stage.setAttribute("data-dragging", "false");
    }

    _flashCopy(label) {
      var btn = this._copyBtn;
      btn.textContent = label;
      clearTimeout(this._copyTimer);
      this._copyTimer = setTimeout(function () {
        btn.textContent = "Copy";
      }, 1400);
    }

    _copyAsset() {
      var self = this;
      if (!navigator.clipboard) {
        this._flashCopy("Unavailable");
        return;
      }
      if (this._currentSvgText) {
        navigator.clipboard
          .writeText(this._currentSvgText)
          .then(function () {
            self._flashCopy("SVG Copied");
          })
          .catch(function () {
            self._flashCopy("Failed");
          });
        return;
      }
      if (this._currentSrc) {
        var absUrl = new URL(this._currentSrc, window.location.href).href;
        if (/\.svg(?:$|[?#])/i.test(this._currentSrc)) {
          fetch(absUrl)
            .then(function (r) {
              if (!r.ok) throw new Error("HTTP " + r.status);
              return r.text();
            })
            .then(function (txt) {
              return navigator.clipboard.writeText(txt);
            })
            .then(function () {
              self._flashCopy("SVG Copied");
            })
            .catch(function () {
              navigator.clipboard
                .writeText(absUrl)
                .then(function () {
                  self._flashCopy("URL Copied");
                })
                .catch(function () {
                  self._flashCopy("Failed");
                });
            });
          return;
        }
        navigator.clipboard
          .writeText(absUrl)
          .then(function () {
            self._flashCopy("URL Copied");
          })
          .catch(function () {
            self._flashCopy("Failed");
          });
      }
    }
  }

  if (!customElements.get("wn-media-viewer")) {
    customElements.define("wn-media-viewer", WnMediaViewer);
  }

  var sharedViewer = null;
  function getViewer() {
    if (!sharedViewer) {
      sharedViewer = document.createElement("wn-media-viewer");
      document.body.appendChild(sharedViewer);
    }
    return sharedViewer;
  }

  function attachElement(el) {
    if (!el || el.dataset.wnMediaBound === "true") return;
    if (el.closest("a") && !el.closest(".mk-svg-canvas")) return;
    el.dataset.wnMediaBound = "true";
    el.style.cursor = "zoom-in";
    if (!el.getAttribute("title")) {
      el.setAttribute("title", "Click to zoom, pan & copy");
    }
    el.addEventListener("click", function (ev) {
      ev.preventDefault();
      getViewer().open(el);
    });
  }

  function attachAll(selector) {
    var sel =
      selector || ".mk-document img, .mk-svg-canvas img, .mk-svg-canvas svg";
    document.querySelectorAll(sel).forEach(attachElement);
  }

  window.WnMediaViewer = {
    attach: attachElement,
    attachAll: attachAll,
    open: function (el) {
      getViewer().open(el);
    },
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      attachAll();
    });
  } else {
    attachAll();
  }
})();
