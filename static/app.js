(function () {
  // Confirm before destructive actions
  document.addEventListener('submit', function (e) {
    var msg = e.target.getAttribute && e.target.getAttribute('data-confirm');
    if (msg && !window.confirm(msg)) e.preventDefault();
  });

  // Medicine autocomplete
  var name = document.getElementById('name'), list = document.getElementById('ac-list');
  if (name && list) {
    var timer;
    var hide = function () { list.hidden = true; name.setAttribute('aria-expanded', 'false'); };
    name.addEventListener('input', function () {
      clearTimeout(timer);
      var q = name.value.trim();
      if (q.length < 2) return hide();
      timer = setTimeout(function () {
        fetch('/api/medicine-search?q=' + encodeURIComponent(q)).then(function (r) { return r.json(); }).then(function (items) {
          list.innerHTML = '';
          if (!items.length) return hide();
          items.forEach(function (it) {
            var b = document.createElement('button');
            b.type = 'button';
            b.setAttribute('role', 'option');
            var t = document.createElement('span'); t.textContent = it.name;
            var s = document.createElement('small'); s.textContent = [it.generic, it.category].filter(Boolean).join(' - ');
            b.appendChild(t); b.appendChild(s);
            b.addEventListener('click', function () {
              name.value = it.name;
              var d = document.getElementById('dosage'); if (d && !d.value) d.value = it.typical_dosage || '';
              hide(); (d || name).focus();
            });
            list.appendChild(b);
          });
          list.hidden = false; name.setAttribute('aria-expanded', 'true');
        }).catch(hide);
      }, 200);
    });
    document.addEventListener('click', function (e) { if (!list.contains(e.target) && e.target !== name) hide(); });
  }

  // Browser reminders (work while the app is open or installed to the home screen)
  if (window.MG_POLL && 'Notification' in window) {
    var bar = document.getElementById('notify-bar'), btn = document.getElementById('notify-btn');
    if (Notification.permission === 'default' && bar && btn) {
      bar.hidden = false;
      btn.addEventListener('click', function () { Notification.requestPermission().then(function (permission) { bar.hidden = true; if (permission === 'granted') poll(); }); });
    }
    var seen = JSON.parse(localStorage.getItem('mg_seen') || '{}');
    var localNow = new Date();
    var todayKey = localNow.getFullYear() + '-' + String(localNow.getMonth()+1).padStart(2,'0') + '-' + String(localNow.getDate()).padStart(2,'0');
    var beep = function () {
      try {
        var c = new (window.AudioContext || window.webkitAudioContext)(), o = c.createOscillator(), g = c.createGain();
        o.frequency.value = 880; g.gain.value = 0.15; o.connect(g); g.connect(c.destination);
        o.start(); o.stop(c.currentTime + 0.35);
      } catch (e) {}
    };
    var poll = function () {
      fetch('/api/due').then(function (r) { return r.ok ? r.json() : []; }).then(function (due) {
        var fresh = due.filter(function (d) { return !seen[todayKey + ':' + d.id + ':' + d.time]; });
        fresh.forEach(function (d) {
          seen[todayKey + ':' + d.id + ':' + d.time] = 1;
          if (Notification.permission === 'granted' && navigator.serviceWorker) {
            navigator.serviceWorker.ready.then(function (reg) {
              reg.showNotification('Time for ' + d.name, { body: d.dosage + '. Tap to confirm.', icon: '/static/icon.svg',
                tag: 'dose-' + d.id, requireInteraction: true, vibrate: [200, 100, 200] });
            });
          }
          beep();
        });
        if (fresh.length) { localStorage.setItem('mg_seen', JSON.stringify(seen)); }
      }).catch(function () {});
    };
    if ('serviceWorker' in navigator) navigator.serviceWorker.register('/sw.js');
    poll(); setInterval(poll, 30000);
  } else if ('serviceWorker' in navigator && window.MG_POLL) { navigator.serviceWorker.register('/sw.js'); }
})();
