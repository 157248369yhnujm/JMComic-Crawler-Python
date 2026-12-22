(function () {
      var root = document.documentElement;
      var media = window.matchMedia('(prefers-color-scheme: dark)');
      var mode = null;
      var canvas = null;
      try {
        mode = localStorage.getItem('jm_theme_mode');
        canvas = localStorage.getItem('jmreader2_canvas_mode');
        if (!canvas) {
          var legacy = localStorage.getItem('jmreader2_canvas');
          if (legacy === 'paper' || legacy === 'warm' || legacy === 'oled') canvas = legacy;
        }
      } catch (e) {}
      if (mode !== 'light' && mode !== 'dark') mode = 'auto';
      if (['auto', 'ink', 'paper', 'warm', 'oled'].indexOf(canvas) === -1) canvas = 'auto';
      var resolved = mode === 'auto' ? (media.matches ? 'dark' : 'light') : mode;
      var bg = canvas === 'auto' ? (resolved === 'light' ? 'paper' : 'ink') : canvas;
      root.dataset.theme = resolved;
      root.dataset.readerCanvas = bg;
      var colors = { ink: '#0a0a0b', paper: '#f2efe9', warm: '#191816', oled: '#000000' };
      var meta = document.getElementById('meta-theme-color');
      if (meta) meta.setAttribute('content', colors[bg] || '#0a0a0b');
    })();
