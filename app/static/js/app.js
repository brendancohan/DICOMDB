(function () {
  // Column visibility toggles on inventory table
  const colToggles = document.querySelectorAll(".col-toggle");
  const applyColVisibility = (cb, save) => {
    const colKey = cb.dataset.col;
    document.querySelectorAll('[data-col-cell="' + colKey + '"]').forEach((el) => {
      el.style.display = cb.checked ? "" : "none";
    });
    if (save) {
      localStorage.setItem("dicomdb_col_" + colKey, cb.checked ? "1" : "0");
    }
  };

  colToggles.forEach((cb) => {
    const colKey = cb.dataset.col;
    const savedState = localStorage.getItem("dicomdb_col_" + colKey);
    if (savedState !== null) {
      cb.checked = savedState === "1";
    }
    applyColVisibility(cb, false);
    cb.addEventListener("change", () => applyColVisibility(cb, true));
  });

  const showAllBtn = document.getElementById("cols-show-all");
  if (showAllBtn) {
    showAllBtn.addEventListener("click", () => {
      colToggles.forEach((cb) => {
        cb.checked = true;
        applyColVisibility(cb, true);
      });
    });
  }

  const resetBtn = document.getElementById("cols-reset-defaults");
  if (resetBtn) {
    resetBtn.addEventListener("click", () => {
      colToggles.forEach((cb) => {
        cb.checked = cb.dataset.defaultVisible === "1";
        localStorage.removeItem("dicomdb_col_" + cb.dataset.col);
        applyColVisibility(cb, false);
      });
    });
  }
})();

async function runConnectivityTest(url, payload, resultElId) {
  const el = document.getElementById(resultElId);
  if (el) {
    el.textContent = "Testing...";
    el.className = "test-result muted";
  }
  try {
    const csrfMeta = document.querySelector('meta[name="csrf-token"]');
    const headers = { "Content-Type": "application/json" };
    if (csrfMeta && csrfMeta.content) {
      headers["X-CSRF-Token"] = csrfMeta.content;
    }
    const resp = await fetch(url, {
      method: "POST",
      headers: headers,
      body: JSON.stringify(payload),
    });
    const data = await resp.json();
    if (el) {
      const stamp = data.checked_at ? " (" + data.checked_at + ")" : "";
      el.textContent = (data.message || (data.ok ? "OK" : "Failed")) + stamp;
      el.className = "test-result " + (data.ok ? "test-ok" : "test-fail");
    }
  } catch (err) {
    if (el) {
      el.textContent = "Request failed: " + err;
      el.className = "test-result test-fail";
    }
  }
}

function runEchoTest(host, port, calledAet, resultElId, aeTitleId) {
  const input = document.getElementById("calling-aet-input");
  const callingAet = input ? input.value.trim() : "";
  const payload = { host: host, port: port, called_aet: calledAet, calling_aet: callingAet };
  if (aeTitleId !== undefined && aeTitleId !== null) {
    payload.ae_title_id = aeTitleId;
  }
  return runConnectivityTest("/api/test-echo", payload, resultElId);
}

function runAllConnectivityTests(kind) {
  document.querySelectorAll('[data-test-kind="' + kind + '"]').forEach((btn) => {
    btn.click();
  });
}

function addAeRow() {
  const container = document.getElementById("ae-rows");
  const tpl = document.getElementById("ae-row-template");
  if (container && tpl) {
    container.appendChild(tpl.content.cloneNode(true));
  }
}

function addRouteRow() {
  const container = document.getElementById("route-rows");
  const tpl = document.getElementById("route-row-template");
  if (container && tpl) {
    container.appendChild(tpl.content.cloneNode(true));
  }
}

(function () {
  const selectAll = document.getElementById("bulk-select-all");
  const bar = document.getElementById("bulk-action-bar");
  const countBadge = document.getElementById("bulk-selected-count");
  const rowCbs = Array.from(document.querySelectorAll(".bulk-row-cb"));
  if (!bar || rowCbs.length === 0) return;

  const selectedIds = () => rowCbs.filter((cb) => cb.checked).map((cb) => cb.value);

  const syncBar = () => {
    const ids = selectedIds();
    bar.style.display = ids.length > 0 ? "flex" : "none";
    if (countBadge) {
      countBadge.textContent = ids.length + " selected";
    }
    if (selectAll) {
      selectAll.checked = ids.length > 0 && ids.length === rowCbs.length;
    }
  };

  if (selectAll) {
    selectAll.addEventListener("change", () => {
      rowCbs.forEach((cb) => {
        cb.checked = selectAll.checked;
      });
      syncBar();
    });
  }
  rowCbs.forEach((cb) => cb.addEventListener("change", syncBar));

  ["bulk-status-form", "bulk-route-form"].forEach((formId) => {
    const form = document.getElementById(formId);
    if (!form) return;
    form.addEventListener("submit", () => {
      form.querySelectorAll('input[name="modality_ids"]').forEach((el) => el.remove());
      selectedIds().forEach((id) => {
        const hidden = document.createElement("input");
        hidden.type = "hidden";
        hidden.name = "modality_ids";
        hidden.value = id;
        form.appendChild(hidden);
      });
    });
  });

  const echoBtn = document.getElementById("bulk-echo-btn");
  const echoStatus = document.getElementById("bulk-echo-status");
  if (echoBtn) {
    echoBtn.addEventListener("click", async () => {
      const ids = selectedIds().map((x) => parseInt(x, 10));
      if (ids.length === 0) return;
      if (echoStatus) echoStatus.textContent = "Running C-ECHO sweep...";
      echoBtn.disabled = true;
      try {
        const csrfMeta = document.querySelector('meta[name="csrf-token"]');
        const headers = { "Content-Type": "application/json" };
        if (csrfMeta && csrfMeta.content) {
          headers["X-CSRF-Token"] = csrfMeta.content;
        }
        const resp = await fetch("/api/bulk-echo", {
          method: "POST",
          headers: headers,
          body: JSON.stringify({ modality_ids: ids }),
        });
        const data = await resp.json();
        if (!resp.ok || !data.ok) {
          if (echoStatus) echoStatus.textContent = data.message || "Sweep failed";
          return;
        }
        if (echoStatus) {
          echoStatus.textContent =
            "Sweep complete: " +
            data.ok_count +
            " OK, " +
            data.fail_count +
            " failed, " +
            data.skipped_count +
            " skipped";
        }
        const byMod = {};
        (data.results || []).forEach((r) => {
          const cur = byMod[r.modality_id] || { anyFail: false, checkedAt: "" };
          if (!r.ok) cur.anyFail = true;
          if (r.checked_at && r.checked_at > cur.checkedAt) cur.checkedAt = r.checked_at;
          byMod[r.modality_id] = cur;
        });
        Object.keys(byMod).forEach((modId) => {
          const cell = document.querySelector('[data-connectivity-cell="' + modId + '"]');
          if (!cell) return;
          const info = byMod[modId];
          cell.innerHTML =
            '<span class="badge ' +
            (info.anyFail ? "badge-danger" : "badge-ok") +
            '">' +
            (info.anyFail ? "Fail" : "OK") +
            '</span><div class="small muted" style="white-space:nowrap;">' +
            info.checkedAt +
            "</div>";
        });
      } catch (err) {
        if (echoStatus) echoStatus.textContent = "Sweep error: " + err;
      } finally {
        echoBtn.disabled = false;
      }
    });
  }
})();

(function () {
  const btn = document.getElementById("theme-toggle-btn");
  if (!btn) return;
  const syncLabel = () => {
    btn.textContent = document.documentElement.dataset.theme === "dark" ? "Light" : "Dark";
  };
  syncLabel();
  btn.addEventListener("click", () => {
    const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = next;
    localStorage.setItem("dicomdb_theme", next);
    syncLabel();
  });
})();

function copyText(text, btn) {
  const done = () => {
    if (!btn) return;
    const orig = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(() => {
      btn.textContent = orig;
    }, 1200);
  };
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(done).catch(() => {});
    return;
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.select();
  try {
    document.execCommand("copy");
    done();
  } finally {
    ta.remove();
  }
}

document.addEventListener("keydown", (e) => {
  const target = e.target;
  const tag = target && target.tagName ? target.tagName.toLowerCase() : "";
  if (e.key === "/" && tag !== "input" && tag !== "textarea" && tag !== "select") {
    const search = document.getElementById("q") || document.getElementById("dest-q");
    if (search) {
      e.preventDefault();
      search.focus();
      search.select();
    }
  } else if (e.key === "Escape" && (target.id === "q" || target.id === "dest-q")) {
    target.blur();
  }
});
