const state = {
  profileId: "default",
  lat: 37.7749,
  lng: -122.4194,
  locationLabel: "San Francisco, CA",
  availableMinutes: 90,
  radiusKm: 5,
  adventure: 0.35,
  minRating: 4.0,
  openNowOnly: false,
  excludePlaceIds: [],
  currentActivity: null,
};

const els = {
  sourceBadge: document.getElementById("source-badge"),
  interactionCount: document.getElementById("interaction-count"),
  locationInput: document.getElementById("location-input"),
  locationMeta: document.getElementById("location-meta"),
  geocodeResults: document.getElementById("geocode-results"),
  searchLocBtn: document.getElementById("search-loc-btn"),
  gpsBtn: document.getElementById("gps-btn"),
  timeChips: document.getElementById("time-chips"),
  timeDisplay: document.getElementById("time-display"),
  radiusSlider: document.getElementById("radius-slider"),
  radiusDisplay: document.getElementById("radius-display"),
  adventureSlider: document.getElementById("adventure-slider"),
  adventureDisplay: document.getElementById("adventure-display"),
  minRatingSelect: document.getElementById("min-rating-select"),
  openNowToggle: document.getElementById("open-now-toggle"),
  boringBtn: document.getElementById("boring-btn"),
  boringBtnLabel: document.getElementById("boring-btn-label"),
  statusLine: document.getElementById("status-line"),
  emptyState: document.getElementById("empty-state"),
  resultCard: document.getElementById("result-card"),
  resCategory: document.getElementById("res-category"),
  resPrice: document.getElementById("res-price"),
  resOpen: document.getElementById("res-open"),
  resSource: document.getElementById("res-source"),
  resName: document.getElementById("res-name"),
  resRating: document.getElementById("res-rating"),
  resDistance: document.getElementById("res-distance"),
  resDuration: document.getElementById("res-duration"),
  resSummary: document.getElementById("res-summary"),
  resAddress: document.getElementById("res-address"),
  resReasons: document.getElementById("res-reasons"),
  resMapsLink: document.getElementById("res-maps-link"),
  resWebLink: document.getElementById("res-web-link"),
  resPoolMeta: document.getElementById("res-pool-meta"),
  fbLetsGo: document.getElementById("fb-lets-go"),
  fbSave: document.getElementById("fb-save"),
  fbSkip: document.getElementById("fb-skip"),
  fbDislike: document.getElementById("fb-dislike"),
  profileToggle: document.getElementById("profile-toggle"),
  profileDrawer: document.getElementById("profile-drawer"),
  drawerBackdrop: document.getElementById("drawer-backdrop"),
  drawerClose: document.getElementById("drawer-close"),
  vibeBars: document.getElementById("vibe-bars"),
  historyList: document.getElementById("history-list"),
  resetProfileBtn: document.getElementById("reset-profile-btn"),
};

function formatMinutes(mins) {
  if (mins < 60) return `${mins} min`;
  const hrs = mins / 60;
  return Number.isInteger(hrs) ? `${hrs} hour${hrs > 1 ? "s" : ""}` : `${hrs.toFixed(1)} hours`;
}

function formatPrice(level) {
  if (!level || level <= 0) return "Free / $";
  return "$".repeat(Math.min(level, 4));
}

function updateLocationMeta() {
  els.locationMeta.textContent = `${state.locationLabel} (${state.lat.toFixed(3)}, ${state.lng.toFixed(3)})`;
}

function updateRadiusLabel() {
  const miles = (state.radiusKm * 0.621371).toFixed(1);
  els.radiusDisplay.textContent = `${state.radiusKm} km (${miles} mi)`;
}

function updateAdventureLabel() {
  const pct = Math.round(state.adventure * 100);
  if (pct <= 15) els.adventureDisplay.textContent = "Safe bets";
  else if (pct <= 45) els.adventureDisplay.textContent = "Balanced";
  else if (pct <= 75) els.adventureDisplay.textContent = "Adventurous";
  else els.adventureDisplay.textContent = "Wildcard";
}

async function loadStatus() {
  try {
    const res = await fetch("/api/status");
    const data = await res.json();
    state.lat = data.default_lat;
    state.lng = data.default_lng;
    updateLocationMeta();

    if (data.source_mode === "google_places") {
      els.sourceBadge.textContent = "Google Places Live";
      els.sourceBadge.className = "source-badge live";
    } else {
      els.sourceBadge.textContent = "Demo Mode (add API key for live)";
      els.sourceBadge.className = "source-badge demo";
      els.sourceBadge.title = "Set GOOGLE_PLACES_API_KEY in .env to query live Google Places";
    }
  } catch (err) {
    els.sourceBadge.textContent = "Offline";
  }
}

async function loadProfile() {
  try {
    const res = await fetch(`/api/profiles/${encodeURIComponent(state.profileId)}`);
    const data = await res.json();
    els.interactionCount.textContent = String(data.total_interactions);
    renderProfileDrawer(data);
  } catch (err) {
    console.error("Failed to load profile", err);
  }
}

function renderProfileDrawer(profile) {
  els.vibeBars.innerHTML = "";
  if (!profile.top_vibes || profile.top_vibes.length === 0) {
    els.vibeBars.innerHTML = `<p class="drawer-sub">Press the button and rate a few ideas to build your taste profile.</p>`;
  } else {
    const maxAbs = Math.max(0.5, ...profile.top_vibes.map((v) => Math.abs(v.score)));
    for (const v of profile.top_vibes) {
      const normalized = Math.max(8, Math.min(100, Math.round(((v.score + maxAbs) / (2 * maxAbs)) * 100)));
      const row = document.createElement("div");
      row.className = "vibe-row";

      const rowTop = document.createElement("div");
      rowTop.className = "vibe-row-top";
      const labelSpan = document.createElement("span");
      labelSpan.textContent = v.label;
      const scoreSpan = document.createElement("span");
      scoreSpan.textContent = `${v.score >= 0 ? "+" : ""}${v.score.toFixed(2)}`;
      rowTop.append(labelSpan, scoreSpan);

      const track = document.createElement("div");
      track.className = "vibe-track";
      const fill = document.createElement("div");
      fill.className = "vibe-fill";
      fill.style.width = `${normalized}%`;
      track.appendChild(fill);

      row.append(rowTop, track);
      els.vibeBars.appendChild(row);
    }
  }

  els.historyList.innerHTML = "";
  if (!profile.recent_history || profile.recent_history.length === 0) {
    els.historyList.innerHTML = `<li class="drawer-sub">No feedback recorded yet.</li>`;
  } else {
    const labels = {
      lets_go: "Let's Go",
      save: "Saved",
      skip: "Skipped",
      not_for_me: "Not My Vibe",
    };
    for (const item of profile.recent_history) {
      const li = document.createElement("li");
      li.className = "history-item";

      const info = document.createElement("div");
      const strong = document.createElement("strong");
      strong.textContent = item.name;
      const small = document.createElement("small");
      small.textContent = item.primary_type_label;
      info.append(strong, small);

      const badge = document.createElement("span");
      badge.className = "pill pill-muted";
      badge.textContent = labels[item.action] || item.action;

      li.append(info, badge);
      els.historyList.appendChild(li);
    }
  }
}

async function pressBoringButton() {
  els.boringBtn.classList.add("loading");
  els.boringBtnLabel.textContent = "SPINNING…";
  els.statusLine.textContent = "Scoring top nearby places for your vibe…";

  try {
    const res = await fetch("/api/suggest", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        profile_id: state.profileId,
        lat: state.lat,
        lng: state.lng,
        radius_km: state.radiusKm,
        available_minutes: state.availableMinutes,
        min_rating: state.minRating,
        open_now_only: state.openNowOnly,
        adventure: state.adventure,
        exclude_place_ids: state.excludePlaceIds.slice(-12),
      }),
    });

    if (!res.ok) {
      const err = await res.json().catch(() => ({ detail: "Request failed" }));
      state.currentActivity = null;
      els.resultCard.classList.add("hidden");
      els.emptyState.classList.remove("hidden");
      els.statusLine.textContent = err.detail || "Could not find a match.";
      return;
    }

    const data = await res.json();
    state.currentActivity = data.activity;
    renderSuggestion(data);
    els.statusLine.textContent = "";
  } catch (err) {
    els.statusLine.textContent = "Network error while fetching a suggestion.";
  } finally {
    els.boringBtn.classList.remove("loading");
    els.boringBtnLabel.textContent = "I'M BORED";
  }
}

function renderSuggestion(data) {
  const act = data.activity;
  els.emptyState.classList.add("hidden");
  els.resultCard.classList.remove("hidden");

  // Re-trigger pop animation
  els.resultCard.style.animation = "none";
  void els.resultCard.offsetWidth;
  els.resultCard.style.animation = "";

  els.resCategory.textContent = act.primary_type_label;
  els.resPrice.textContent = formatPrice(act.price_level);

  if (act.open_now === true) {
    els.resOpen.classList.remove("hidden");
    els.resOpen.textContent = "Open now";
  } else {
    els.resOpen.classList.add("hidden");
  }

  if (act.source === "demo") {
    els.resSource.classList.remove("hidden");
  } else {
    els.resSource.classList.add("hidden");
  }

  els.resName.textContent = act.name;
  els.resRating.textContent = act.rating
    ? `${act.rating.toFixed(1)} ★ (${act.user_rating_count.toLocaleString()})`
    : "New spot";

  const km = act.distance_km ?? 0;
  const mi = (km * 0.621371).toFixed(1);
  els.resDistance.textContent = `${km.toFixed(1)} km · ${mi} mi`;
  els.resDuration.textContent = `~${act.estimated_duration_min} min`;

  els.resSummary.textContent = act.summary || "";
  els.resSummary.classList.toggle("hidden", !act.summary);
  els.resAddress.textContent = act.address || "";

  els.resReasons.innerHTML = "";
  for (const reason of data.reasons || []) {
    const li = document.createElement("li");
    li.textContent = reason;
    els.resReasons.appendChild(li);
  }

  els.resMapsLink.href =
    act.google_maps_uri ||
    `https://www.google.com/maps/search/?api=1&query=${encodeURIComponent(act.name)}`;

  if (act.website_uri) {
    els.resWebLink.href = act.website_uri;
    els.resWebLink.classList.remove("hidden");
  } else {
    els.resWebLink.classList.add("hidden");
  }

  els.resPoolMeta.textContent = `Picked from ${data.candidates_considered} nearby spots`;
}

async function sendFeedback(action, autoNext = false) {
  if (!state.currentActivity) return;
  const act = state.currentActivity;
  if (!state.excludePlaceIds.includes(act.place_id)) {
    state.excludePlaceIds.push(act.place_id);
  }

  try {
    const res = await fetch("/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        profile_id: state.profileId,
        place_id: act.place_id,
        action,
        available_minutes: state.availableMinutes,
        distance_km: act.distance_km ?? 2.0,
      }),
    });
    if (res.ok) {
      await loadProfile();
      if (action === "lets_go") {
        els.statusLine.textContent = `Locked in "${act.name}" — taste profile updated!`;
      } else if (action === "save") {
        els.statusLine.textContent = `Saved "${act.name}" to your taste profile.`;
      }
    }
  } catch (err) {
    console.error("Feedback failed", err);
  }

  if (autoNext) {
    await pressBoringButton();
  }
}

async function searchLocation() {
  const q = els.locationInput.value.trim();
  if (q.length < 2) return;
  els.statusLine.textContent = `Searching "${q}"…`;
  try {
    const res = await fetch(`/api/geocode?q=${encodeURIComponent(q)}`);
    const results = await res.json();
    els.geocodeResults.innerHTML = "";
    if (!results.length) {
      els.statusLine.textContent = "No matching places found.";
      els.geocodeResults.classList.add("hidden");
      return;
    }
    for (const item of results) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "geocode-item";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = item.name;
      const addrSmall = document.createElement("small");
      addrSmall.textContent = item.address;
      btn.append(nameSpan, addrSmall);
      btn.addEventListener("click", () => {
        state.lat = item.lat;
        state.lng = item.lng;
        state.locationLabel = item.name;
        state.excludePlaceIds = [];
        els.locationInput.value = item.name;
        els.geocodeResults.classList.add("hidden");
        updateLocationMeta();
        els.statusLine.textContent = `Location set to ${item.name}`;
      });
      els.geocodeResults.appendChild(btn);
    }
    els.geocodeResults.classList.remove("hidden");
    els.statusLine.textContent = "";
  } catch (err) {
    els.statusLine.textContent = "Location search failed.";
  }
}

function useBrowserLocation() {
  if (!navigator.geolocation) {
    els.statusLine.textContent = "Browser geolocation is not supported here.";
    return;
  }
  els.statusLine.textContent = "Getting your current location…";
  navigator.geolocation.getCurrentPosition(
    (pos) => {
      state.lat = pos.coords.latitude;
      state.lng = pos.coords.longitude;
      state.locationLabel = "Current Location";
      state.excludePlaceIds = [];
      updateLocationMeta();
      els.statusLine.textContent = "Location updated via GPS.";
    },
    () => {
      els.statusLine.textContent = "Location permission denied — type a city instead.";
    }
  );
}

function toggleDrawer(open) {
  if (!open && els.profileDrawer.contains(document.activeElement)) {
    els.profileToggle.focus();
  }
  els.profileDrawer.classList.toggle("hidden", !open);
  els.profileDrawer.setAttribute("aria-hidden", String(!open));
  if (open) loadProfile();
}

// Event bindings
els.boringBtn.addEventListener("click", pressBoringButton);
els.fbLetsGo.addEventListener("click", () => sendFeedback("lets_go", false));
els.fbSave.addEventListener("click", () => sendFeedback("save", false));
els.fbSkip.addEventListener("click", () => sendFeedback("skip", true));
els.fbDislike.addEventListener("click", () => sendFeedback("not_for_me", true));

els.timeChips.addEventListener("click", (e) => {
  const btn = e.target.closest(".chip");
  if (!btn) return;
  for (const c of els.timeChips.querySelectorAll(".chip")) c.classList.remove("active");
  btn.classList.add("active");
  state.availableMinutes = Number(btn.dataset.minutes);
  els.timeDisplay.textContent = formatMinutes(state.availableMinutes);
});

els.radiusSlider.addEventListener("input", () => {
  state.radiusKm = Number(els.radiusSlider.value);
  updateRadiusLabel();
});

els.adventureSlider.addEventListener("input", () => {
  state.adventure = Number(els.adventureSlider.value) / 100;
  updateAdventureLabel();
});

els.minRatingSelect.addEventListener("change", () => {
  state.minRating = Number(els.minRatingSelect.value);
});

els.openNowToggle.addEventListener("change", () => {
  state.openNowOnly = els.openNowToggle.checked;
});

els.searchLocBtn.addEventListener("click", searchLocation);
els.locationInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter") {
    e.preventDefault();
    searchLocation();
  }
});
els.gpsBtn.addEventListener("click", useBrowserLocation);

els.profileToggle.addEventListener("click", () => toggleDrawer(true));
els.drawerBackdrop.addEventListener("click", () => toggleDrawer(false));
els.drawerClose.addEventListener("click", () => toggleDrawer(false));

els.resetProfileBtn.addEventListener("click", async () => {
  await fetch(`/api/profiles/${encodeURIComponent(state.profileId)}/reset`, { method: "POST" });
  state.excludePlaceIds = [];
  await loadProfile();
  els.statusLine.textContent = "Taste profile reset.";
});

// Init
updateRadiusLabel();
updateAdventureLabel();
loadStatus();
loadProfile();
