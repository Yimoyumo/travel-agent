(function () {
  "use strict";
  document.documentElement.classList.add("js");

  var tabs = Array.prototype.slice.call(
    document.querySelectorAll('[role="tab"][data-day-target]')
  );
  var panels = Array.prototype.slice.call(
    document.querySelectorAll('[role="tabpanel"]')
  );

  function activateTab(tab, focusTab) {
    var targetId = tab.getAttribute("data-day-target");
    tabs.forEach(function (candidate) {
      var selected = candidate === tab;
      candidate.setAttribute("aria-selected", selected ? "true" : "false");
      candidate.setAttribute("tabindex", selected ? "0" : "-1");
    });
    panels.forEach(function (panel) {
      panel.classList.toggle("is-active", panel.id === targetId);
    });
    if (focusTab) {
      tab.focus();
    }
  }

  if (tabs.length > 0) {
    var initialTab = tabs.filter(function (tab) {
      return tab.getAttribute("aria-selected") === "true";
    })[0] || tabs[0];
    activateTab(initialTab, false);
    tabs.forEach(function (tab, index) {
      tab.addEventListener("click", function () {
        activateTab(tab, false);
      });
      tab.addEventListener("keydown", function (event) {
        var nextIndex = null;
        if (event.key === "ArrowRight" || event.key === "ArrowDown") {
          nextIndex = (index + 1) % tabs.length;
        } else if (event.key === "ArrowLeft" || event.key === "ArrowUp") {
          nextIndex = (index - 1 + tabs.length) % tabs.length;
        } else if (event.key === "Home") {
          nextIndex = 0;
        } else if (event.key === "End") {
          nextIndex = tabs.length - 1;
        }
        if (nextIndex !== null) {
          event.preventDefault();
          activateTab(tabs[nextIndex], true);
        }
      });
    });
  }

  function readChecked(key) {
    try {
      var raw = window.localStorage.getItem(key);
      if (raw === null) {
        return false;
      }
      return JSON.parse(raw) === true;
    } catch (error) {
      return false;
    }
  }

  function writeChecked(key, checked) {
    try {
      window.localStorage.setItem(key, JSON.stringify(checked === true));
    } catch (error) {
      return;
    }
  }

  var bookingRoot = document.querySelector("[data-booking-scope]");
  if (bookingRoot) {
    var scope = bookingRoot.getAttribute("data-booking-scope") || "";
    var checks = bookingRoot.querySelectorAll(
      "input.booking-check[data-booking-key]"
    );
    Array.prototype.forEach.call(checks, function (box) {
      var itemKey = box.getAttribute("data-booking-key") || "";
      var storageKey = "travel-agent:booking:" + scope + ":" + itemKey;
      box.checked = readChecked(storageKey);
      var row = box.closest ? box.closest(".booking-item") : null;
      if (row) {
        row.classList.toggle("is-checked", box.checked === true);
      }
      box.addEventListener("change", function () {
        writeChecked(storageKey, box.checked);
        if (row) {
          row.classList.toggle("is-checked", box.checked === true);
        }
      });
    });
  }
})();
