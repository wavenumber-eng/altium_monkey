/**
 * <mk-media-viewer> — Monkey Kit pan/zoom modal Web Component
 * for documentation images and vector SVGs.
 *
 * Uses true SVG `viewBox` zooming/panning for inline vector SVGs so deep zoom
 * (up to 40x) stays 100% razor-sharp with zero GPU-layer pixelation, falling
 * back cleanly to CSS transforms for raster images.
 *
 * Inherits the active host page theme tokens (--mk-bg, --mk-panel,
 * --mk-panel-raised, --mk-border, --mk-accent, --mk-text, --mk-text-dim,
 * --mk-error, --mk-body-font) so Amber dark and Light parchment themes match
 * seamlessly.
 */
(function () {
  "use strict";

  var MIN_SCALE = 0.25;
  var MAX_SCALE = 40;

  var TEMPLATE = document.createElement("template");
  TEMPLATE.innerHTML = [
    "<style>",
    ":host{position:fixed;inset:0;z-index:1200;display:flex;align-items:center;justify-content:center;padding:3vh 3vw;box-sizing:border-box;font-family:var(--mk-body-font,ui-monospace,SFMono-Regular,Consolas,monospace);color:var(--mk-text,#f9d987);background:rgba(5,4,3,0.78);backdrop-filter:blur(4px);}",
    ":host([data-theme='light']){background:rgba(56,52,46,0.45);}",
    ":host([hidden]){display:none;}",
    ".modal{width:min(76vw,1280px);height:min(76vh,840px);min-width:min(360px,92vw);min-height:min(320px,84vh);max-width:92vw;max-height:90vh;display:flex;flex-direction:column;overflow:hidden;border-radius:var(--mk-radius,0);background:var(--mk-panel,#0c0904);border:1px solid var(--mk-border,#654500);box-shadow:0 24px 64px rgba(0,0,0,0.65);}",
    ":host([data-theme='light']) .modal{box-shadow:0 18px 48px rgba(42,38,33,0.28);}",
    ".bar{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:8px 12px;background:var(--mk-panel-raised,#151005);border-bottom:1px solid var(--mk-border,#654500);font-size:12.5px;flex-shrink:0;}",
    ".title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--mk-text-dim,#b9954e);min-width:0;}",
    ".controls{display:flex;align-items:center;gap:6px;flex-shrink:0;}",
    ".sep{width:1px;height:18px;background:var(--mk-border,#654500);margin:0 2px;opacity:0.65;}",
    "button{display:inline-flex;align-items:center;justify-content:center;gap:4px;height:28px;padding:0 9px;border:1px solid var(--mk-border,#654500);border-radius:var(--mk-radius-sm,0);background:var(--mk-input,#090704);color:var(--mk-text,#f9d987);font:inherit;font-size:12px;cursor:pointer;transition:border-color 120ms,color 120ms,background 120ms;}",
    "button:hover{border-color:var(--mk-accent,#f0a400);color:var(--mk-accent-bright,#f7ce75);background:var(--mk-panel-raised,#151005);}",
    "button.close:hover{border-color:var(--mk-error,#ff5a65);color:var(--mk-error,#ff5a65);}",
    ".stage{position:relative;flex:1 1 auto;overflow:hidden;display:flex;align-items:center;justify-content:center;padding:16px;box-sizing:border-box;background:var(--mk-bg,#050403);cursor:grab;user-select:none;touch-action:none;}",
    ".stage[data-dragging='true']{cursor:grabbing;}",
    ".viewport{position:relative;width:100%;height:100%;display:flex;align-items:center;justify-content:center;transform-origin:center center;}",
    ".frame{display:flex;align-items:center;justify-content:center;max-width:100%;max-height:100%;padding:10px;box-sizing:border-box;border-radius:var(--mk-radius,0);border:1px solid var(--mk-border,#654500);}",
    ".stage[data-bg='light'] .frame{background:#fbfaf5;}",
    ".stage[data-bg='dark'] .frame{background:#0c0904;}",
    ".stage[data-bg='dark'][data-ink='mono'] .frame img,.stage[data-bg='dark'][data-ink='mono'] .frame svg{filter:invert(0.92) hue-rotate(180deg);}",
    ".frame.has-svg{width:100%;height:100%;}",
    ".frame img{display:block;max-width:100%;max-height:100%;width:auto;height:auto;pointer-events:none;}",
    ".frame svg{display:block;width:100%;height:100%;pointer-events:none;}",
    ".hint{position:absolute;bottom:10px;left:50%;transform:translateX(-50%);padding:3px 10px;border-radius:var(--mk-radius-sm,0);background:var(--mk-panel,#0c0904);border:1px solid var(--mk-border,#654500);color:var(--mk-text-dim,#b9954e);font-size:11px;pointer-events:none;white-space:nowrap;opacity:0.9;}",
    "</style>",
    "<div class='modal' id='modal'>",
    "  <div class='bar'>",
    "    <span class='title' id='title'></span>",
    "    <div class='controls'>",
    "      <button type='button' id='zoom-out' title='Zoom out (-)'>&minus;</button>",
    "      <button type='button' id='zoom-reset' title='Reset zoom (0)'>100%</button>",
    "      <button type='button' id='zoom-in' title='Zoom in (+)'>+</button>",
    "      <span class='sep'></span>",
    "      <button type='button' class='close' id='close-btn' title='Close (Esc)'>&times;</button>",
    "    </div>",
    "  </div>",
    "  <div class='stage' id='stage' data-bg='dark'>",
    "    <div class='viewport' id='viewport'><div class='frame' id='frame'></div></div>",
    "    <div class='hint'>Scroll to zoom &middot; Drag to pan &middot; Double-click to zoom &middot; Esc to close</div>",
    "  </div>",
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

  class MkMediaViewer extends HTMLElement {
    constructor() {
      super();
      this._shadow = this.attachShadow({ mode: "open" });
      this._shadow.appendChild(TEMPLATE.content.cloneNode(true));

      this._modal = this._shadow.getElementById("modal");
      this._stage = this._shadow.getElementById("stage");
      this._viewport = this._shadow.getElementById("viewport");
      this._frame = this._shadow.getElementById("frame");
      this._titleEl = this._shadow.getElementById("title");
      this._resetBtn = this._shadow.getElementById("zoom-reset");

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

      // Clicking the dimmed backdrop outside the modal closes it.
      this.addEventListener("click", function (ev) {
        var path = ev.composedPath ? ev.composedPath() : [];
        if (path.indexOf(self._modal) === -1) {
          self.close();
        }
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
      this._frame.classList.add("has-svg");
      var imported = document.importNode(svgEl, true);
      this._frame.appendChild(imported);
      this._svgEl = imported;
      this._origVb = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
      this._vb = { x: vb.x, y: vb.y, w: vb.w, h: vb.h };
      this._scale = 1;
      this._applyTransform();
      return true;
    }

    _resolveCanvasMode(target) {
      var svgFrame = target && target.closest ? target.closest(".mk-svg-frame") : null;
      if (svgFrame) {
        return {
          bg: svgFrame.getAttribute("data-canvas") === "dark" ? "dark" : "light",
          ink: svgFrame.getAttribute("data-svg-ink") || "color",
        };
      }
      var theme = document.documentElement.getAttribute("data-theme") || "amber";
      return {
        bg: theme === "light" ? "light" : "dark",
        ink: "color",
      };
    }

    open(target) {
      var self = this;
      var token = ++this._openToken;
      this._svgEl = null;
      this._origVb = null;
      this._vb = null;
      this._frame.innerHTML = "";
      this._frame.classList.remove("has-svg");
      this.resetView();

      var activeTheme = document.documentElement.getAttribute("data-theme") || "amber";
      this.setAttribute("data-theme", activeTheme);

      var canvas = this._resolveCanvasMode(target);
      this._stage.setAttribute("data-bg", canvas.bg);
      this._stage.setAttribute("data-ink", canvas.ink);

      if (target && target.tagName && target.tagName.toLowerCase() === "svg") {
        var clone = target.cloneNode(true);
        var title =
          target.getAttribute("aria-label") ||
          target.getAttribute("data-title") ||
          "Figure";
        this._titleEl.textContent = title;
        this.hidden = false;
        if (!this._mountInlineSvg(clone)) {
          this._frame.appendChild(clone);
        }
        return;
      }

      var src = (target && target.getAttribute("src")) || "";
      var alt = (target && target.getAttribute("alt")) || src;
      var isSvg = /\.svg(?:$|[?#])/i.test(src);
      this._titleEl.textContent = alt;

      var fallbackImg = document.createElement("img");
      fallbackImg.src = src;
      fallbackImg.alt = alt;
      this._frame.appendChild(fallbackImg);
      this.hidden = false;

      // Upgrade .svg assets to live inline vector DOM with true viewBox zooming
      // so deep zoom stays 100% razor-sharp.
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
  }

  if (!customElements.get("mk-media-viewer")) {
    customElements.define("mk-media-viewer", MkMediaViewer);
  }

  var sharedViewer = null;
  function getViewer() {
    if (!sharedViewer) {
      sharedViewer = document.createElement("mk-media-viewer");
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
      el.setAttribute("title", "Click to zoom & pan");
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

  window.MkMediaViewer = {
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
