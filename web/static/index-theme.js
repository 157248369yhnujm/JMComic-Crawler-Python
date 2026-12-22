(function () {
      if (location.pathname === '/static/index.html') {
        history.replaceState(history.state, '', '/' + location.search + location.hash);
      }
      var root = document.documentElement;
      var media = window.matchMedia('(prefers-color-scheme: dark)');
      var mode = null;
      try { mode = localStorage.getItem('jm_theme_mode'); } catch (e) {}
      if (mode !== 'light' && mode !== 'dark') mode = 'auto';
      var resolved = mode === 'auto' ? (media.matches ? 'dark' : 'light') : mode;
      root.dataset.theme = resolved;
      var meta = document.getElementById('meta-theme-color');
      if (meta) meta.setAttribute('content', resolved === 'dark' ? '#0b0b0d' : '#f4f0e8');
    })();
