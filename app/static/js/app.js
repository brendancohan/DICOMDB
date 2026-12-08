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
      el.textContent = data.message || (data.ok ? "OK" : "Failed");
      el.className = "test-result " + (data.ok ? "test-ok" : "test-fail");
    }
  } catch (err) {
    if (el) {
      el.textContent = "Request failed: " + err;
      el.className = "test-result test-fail";
    }
  }
}

function runEchoTest(host, port, calledAet, resultElId) {
  const input = document.getElementById("calling-aet-input");
  const callingAet = input ? input.value.trim() : "";
  return runConnectivityTest(
    "/api/test-echo",
    { host: host, port: port, called_aet: calledAet, calling_aet: callingAet },
    resultElId
  );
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
