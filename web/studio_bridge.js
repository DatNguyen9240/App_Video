/**
 * Studio Dual-Backend Bridge for Vercel Standalone UI
 * Routes Luong 1 & 2 (/api/* and /output-final/*) to user's Studio Backend (Cloudflare Tunnel / VPS)
 * while Luong 3 (AutoPub) continues calling Railway directly via autopub_mixin.js.
 */
(function () {
  const URL_KEY = 'studio_api_url';
  const TOKEN_KEY = 'studio_api_token';

  function normalizeBaseUrl(raw) {
    const s = String(raw || '').trim().replace(/\/+$/, '');
    return /^https?:\/\//i.test(s) ? s : '';
  }

  function bootstrapFromQuery() {
    try {
      const params = new URLSearchParams(window.location.search || '');
      let changed = false;
      const qpUrl = params.get('studio');
      if (qpUrl && /^https?:\/\//i.test(qpUrl)) {
        localStorage.setItem(URL_KEY, normalizeBaseUrl(qpUrl));
        params.delete('studio');
        changed = true;
      }
      const qpTok = params.get('studio_token');
      if (qpTok !== null) {
        if (qpTok.trim()) {
          localStorage.setItem(TOKEN_KEY, qpTok.trim());
        } else {
          localStorage.removeItem(TOKEN_KEY);
        }
        params.delete('studio_token');
        changed = true;
      }
      if (changed && window.history && window.history.replaceState) {
        const qs = params.toString();
        const nextUrl = window.location.pathname + (qs ? '?' + qs : '') + (window.location.hash || '');
        window.history.replaceState({}, document.title, nextUrl);
      }
    } catch (e) {}
  }

  bootstrapFromQuery();

  function getStudioConfig() {
    const cfg = (typeof window !== 'undefined' && window.__STUDIO_API_CONFIG__) || {};
    let savedUrl = '';
    let savedTok = '';
    try {
      savedUrl = localStorage.getItem(URL_KEY) || '';
      savedTok = localStorage.getItem(TOKEN_KEY) || '';
    } catch (e) {}
    return {
      standalone: Boolean(cfg.standalone),
      apiUrl: normalizeBaseUrl(savedUrl || cfg.studioApiUrl || ''),
      token: String(savedTok || cfg.studioToken || '').trim()
    };
  }

  function setStudioConfig(apiUrl, token) {
    const cleanUrl = normalizeBaseUrl(apiUrl);
    const cleanTok = String(token || '').trim();
    try {
      if (cleanUrl) localStorage.setItem(URL_KEY, cleanUrl);
      else localStorage.removeItem(URL_KEY);
      if (cleanTok) localStorage.setItem(TOKEN_KEY, cleanTok);
      else localStorage.removeItem(TOKEN_KEY);
    } catch (e) {}
    return getStudioConfig();
  }

  function isStudioRelativePath(rawUrl) {
    if (typeof rawUrl !== 'string') return false;
    return rawUrl.startsWith('/api/') || rawUrl.startsWith('/output-final/');
  }

  function resolveStudioUrl(rawUrl, appendTokenQuery = false) {
    const st = getStudioConfig();
    if (!st.standalone || !st.apiUrl || !isStudioRelativePath(rawUrl)) {
      return rawUrl;
    }
    let full = st.apiUrl + rawUrl;
    if (appendTokenQuery && st.token && !/[?&]token=/.test(full)) {
      full += (full.includes('?') ? '&' : '?') + 'token=' + encodeURIComponent(st.token);
    }
    return full;
  }

  window.__studioGetConfig = getStudioConfig;
  window.__studioSetConfig = setStudioConfig;
  window.__studioHasBackend = function () {
    const st = getStudioConfig();
    return Boolean(st.standalone && st.apiUrl);
  };
  window.__studioResolveUrl = resolveStudioUrl;

  const cfgNow = getStudioConfig();
  if (!cfgNow.standalone || typeof window.fetch !== 'function') {
    return;
  }

  const origFetch = window.fetch.bind(window);
  window.fetch = function (input, init) {
    let url = typeof input === 'string' ? input : (input && input.url ? input.url : '');
    if (typeof url === 'string' && isStudioRelativePath(url)) {
      const st = getStudioConfig();
      if (!st.apiUrl) {
        const body = JSON.stringify({
          success: false,
          ok: false,
          error: 'Chưa cấu hình Studio Backend URL (Cloudflare Tunnel / VPS). Bấm nút "Studio BE" ở thanh trên cùng để nhập URL.'
        });
        return Promise.resolve(
          new Response(body, {
            status: 503,
            headers: { 'Content-Type': 'application/json' }
          })
        );
      }

      const targetUrl = st.apiUrl + url;
      const nextInit = Object.assign({}, init || {});
      const headers = new Headers(
        (init && init.headers) || (typeof input !== 'string' && input && input.headers) || undefined
      );
      if (st.token) {
        headers.set('X-Studio-Token', st.token);
        if (!headers.has('Authorization')) {
          headers.set('Authorization', 'Bearer ' + st.token);
        }
      }
      nextInit.headers = headers;

      if (typeof input === 'string') {
        return origFetch(targetUrl, nextInit);
      }
      return origFetch(new Request(targetUrl, input), nextInit);
    }
    return origFetch(input, init);
  };

  function rewriteElementMediaAttrs(el) {
    if (!el || el.nodeType !== 1) return;
    const st = getStudioConfig();
    if (!st.apiUrl) return;
    for (const attr of ['src', 'href']) {
      if (!el.hasAttribute(attr)) continue;
      const val = el.getAttribute(attr);
      if (val && isStudioRelativePath(val)) {
        const resolved = resolveStudioUrl(val, true);
        if (resolved !== val) {
          el.setAttribute(attr, resolved);
        }
      }
    }
  }

  function scanTree(root) {
    if (!root || root.nodeType !== 1) return;
    rewriteElementMediaAttrs(root);
    const nodes = root.querySelectorAll ? root.querySelectorAll('[src^="/api/"],[src^="/output-final/"],[href^="/api/"],[href^="/output-final/"]') : [];
    for (const node of nodes) {
      rewriteElementMediaAttrs(node);
    }
  }

  function installDomObserver() {
    const target = document.getElementById('app') || document.body;
    if (!target || typeof MutationObserver === 'undefined') return;
    scanTree(target);
    const obs = new MutationObserver((mutations) => {
      for (const m of mutations) {
        if (m.type === 'attributes') {
          rewriteElementMediaAttrs(m.target);
        } else if (m.type === 'childList') {
          for (const added of m.addedNodes) {
            scanTree(added);
          }
        }
      }
    });
    obs.observe(target, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ['src', 'href']
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', installDomObserver);
  } else {
    installDomObserver();
  }
})();
