(function () {
  "use strict";
  var BASE = window.BASE || "";

  // +/- knapper for antall
  document.querySelectorAll("[data-stepper]").forEach(function (box) {
    var input = box.querySelector("input");
    box.querySelectorAll("button").forEach(function (b) {
      b.addEventListener("click", function () {
        var v = parseInt(input.value || "0", 10) + parseInt(b.dataset.d, 10);
        input.value = Math.max(0, v);
        input.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
  });

  function kr(n) { return String(n).replace(/\B(?=(\d{3})+(?!\d))/g, " ") + " kr"; }

  // Sum i ny reservasjon
  var form = document.getElementById("newres");
  if (form) {
    var sumEl = document.getElementById("sum");
    var update = function () {
      var total = 0;
      form.querySelectorAll("input[name^=qty_]").forEach(function (q) {
        var id = q.name.slice(4);
        var p = form.querySelector("input[name=price_" + id + "]");
        total += (parseInt(q.value || "0", 10) || 0) * (parseInt(p.value || "0", 10) || 0);
      });
      total += parseInt(form.querySelector("input[name=delivery_price]").value || "0", 10) || 0;
      sumEl.textContent = kr(total);
    };
    form.addEventListener("input", update);
    update();

    // Kundesøk
    var search = document.getElementById("customer_search");
    var results = document.getElementById("results");
    var hidden = document.getElementById("customer_id");
    var picked = document.getElementById("picked");
    var block = document.getElementById("search_block");
    var timer;
    var pick = function (c) {
      hidden.value = c.id;
      document.getElementById("picked_name").textContent = c.name;
      document.getElementById("picked_info").textContent = [c.phone, c.address].filter(Boolean).join(" · ");
      var warn = document.getElementById("picked_warn");
      if (c.warn) {
        warn.textContent = c.cancelled + " av " + c.total + " tidligere bestillinger avbestilt";
        warn.classList.remove("hidden");
      } else { warn.classList.add("hidden"); }
      // Vis hvordan kunden har tatt kontakt før (krysset kan legges til, ikke fjernes her)
      form.querySelectorAll(".via-grid input[type=checkbox]").forEach(function (cb) {
        cb.checked = (c.via || []).indexOf(cb.name) !== -1;
      });
      picked.classList.remove("hidden");
      block.classList.add("hidden");
      results.innerHTML = "";
    };
    document.getElementById("unpick").addEventListener("click", function () {
      hidden.value = "";
      picked.classList.add("hidden");
      block.classList.remove("hidden");
      search.value = "";
      search.focus();
    });
    search && search.addEventListener("input", function () {
      clearTimeout(timer);
      var q = search.value.trim();
      if (q.length < 2) { results.innerHTML = ""; return; }
      timer = setTimeout(function () {
        fetch(BASE + "/api/kunder?q=" + encodeURIComponent(q), { credentials: "same-origin" })
          .then(function (r) { return r.json(); })
          .then(function (list) {
            results.innerHTML = "";
            if (!list.length) {
              results.innerHTML = '<p class="small">Ingen treff – legg til som ny kunde under.</p>';
              document.getElementById("newcust").open = true;
              var nameField = form.querySelector("input[name=new_name]");
              var phoneField = form.querySelector("input[name=new_phone]");
              if (/^[\d\s+]+$/.test(q)) { phoneField.value = q; } else { nameField.value = q; }
              return;
            }
            list.forEach(function (c) {
              var el = document.createElement("div");
              el.className = "hit";
              var s = document.createElement("strong");
              s.textContent = c.name;
              var info = document.createElement("div");
              info.className = "small";
              info.textContent = [c.phone, c.total + " bestillinger" + (c.cancelled ? ", " + c.cancelled + " avbestilt" : "")].join(" · ");
              el.appendChild(s); el.appendChild(info);
              el.addEventListener("click", function () { pick(c); });
              results.appendChild(el);
            });
          });
      }, 200);
    });
  }

  // Betalingsavtale: legg til / fjern rader
  var plan = document.getElementById("planform");
  if (plan) {
    plan.addEventListener("click", function (e) {
      if (e.target.matches("[data-remove-row]")) { e.target.closest("tr").remove(); }
    });
    var add = document.getElementById("addrow");
    add.addEventListener("click", function () {
      var tbody = plan.querySelector("table tbody") || plan.querySelector("table");
      var tr = document.createElement("tr");
      tr.innerHTML = '<td><input type="date" name="due_date"></td><td><input type="number" inputmode="numeric" name="amount"></td><td class="small">Ny</td><td><button type="button" class="btn tiny ghost" data-remove-row>✕</button></td>';
      tbody.appendChild(tr);
    });
  }

  // Merk meldinger som sendt når man trykker Send eller Kopier (lagres i appen, vises på alle enheter)
  document.addEventListener("click", function (e) {
    var el = e.target.closest && e.target.closest("[data-log-kind]");
    if (!el) return;
    var fd = new FormData();
    fd.append("kind", el.dataset.logKind);
    fd.append("customer_id", el.dataset.logCustomer);
    fd.append("reservation_id", el.dataset.logReservation || "");
    fd.append("season_id", el.dataset.logSeason || "");
    fd.append("via", el.dataset.logVia || "sms");
    var box = el.closest("[data-msg]");
    fetch(BASE + "/meldinger/logg", { method: "POST", body: fd, credentials: "same-origin", keepalive: true })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d || !d.ok || !box) return;
        box.classList.add("is-sent");
        var row = box.closest(".sendrow");
        if (row) row.classList.add("sent");
        var info = box.querySelector(".sentinfo");
        if (info && !info.querySelector("form")) info.textContent = "✓ Sendt " + d.date;
      })
      .catch(function () {});
  }, true);

  // Tilbakeknapp
  var back = document.getElementById("backbtn");
  if (back) {
    back.addEventListener("click", function () {
      if (history.length > 1) { history.back(); } else { location.href = BASE + "/"; }
    });
  }

  // sms:/tel:-lenker har target="_blank". Appen vises i en ramme i Home Assistant, og HA-appen på iPhone
  // sender lenker som åpnes i nytt vindu videre til telefonen (Meldinger / Telefon). Derfor lar vi
  // nettleseren gjøre jobben selv og stopper ikke klikket her.

  // ＋ i bunnmenyen: velg ny reservasjon eller ny kunde
  var plusBtn = document.getElementById("plusbtn");
  var plusMenu = document.getElementById("plusmenu");
  if (plusBtn && plusMenu) {
    plusBtn.addEventListener("click", function (e) {
      e.preventDefault();
      plusMenu.classList.toggle("hidden");
    });
    document.addEventListener("click", function (e) {
      if (plusMenu.classList.contains("hidden")) return;
      if (e.target.closest && (e.target.closest("#plusmenu") || e.target.closest("#plusbtn"))) return;
      plusMenu.classList.add("hidden");
    });
  }

  // Kopier tekst
  function copyText(text, btn) {
    var done = function () {
      if (!btn) return;
      var old = btn.textContent;
      btn.textContent = "Kopiert ✓"; btn.classList.add("copied");
      setTimeout(function () { btn.textContent = old; btn.classList.remove("copied"); }, 1800);
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(done, function () { fallback(); });
    } else { fallback(); }
    function fallback() {
      var ta = document.createElement("textarea");
      ta.value = text; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.focus(); ta.select();
      try { document.execCommand("copy"); done(); } catch (err) { alert(text); }
      document.body.removeChild(ta);
    }
  }
  document.addEventListener("click", function (e) {
    var b = e.target.closest && e.target.closest("[data-copy], [data-copy-from]");
    if (!b) return;
    var text = b.dataset.copy;
    if (b.dataset.copyFrom) {
      var el = document.querySelector(b.dataset.copyFrom);
      text = el ? el.innerText.replace(/\n{3,}/g, "\n\n").trim() : "";
    }
    copyText(text, b);
  });
})();
