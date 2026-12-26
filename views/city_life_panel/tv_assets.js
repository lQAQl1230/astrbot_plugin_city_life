"use strict";
/*
 * tv_assets.js — Living Room Smart TV visual asset pack (icons + console artwork only).
 * Exposes window.cityLifeTvAssets = { icons, consoles, brandColors }.
 * Every value is a static, script-free inline SVG string; UI icons use viewBox 0 0 24 24,
 * console emblems use viewBox 0 0 80 56. UI icons paint with `currentColor`, so CSS sets their tint.
 * `import` / `pet` are aliases kept for tv_ui.js tile keys (same art as `cast` / `assistant`).
 */
(function (root) {
  var SVG_NS = "http://www.w3.org/2000/svg";

  function icon(body) {
    return '<svg xmlns="' + SVG_NS + '" viewBox="0 0 24 24" class="tv-ico" fill="none" stroke="currentColor" ' +
      'stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true" focusable="false">' +
      body + "</svg>";
  }

  function consoleArt(label, body) {
    return '<svg xmlns="' + SVG_NS + '" viewBox="0 0 80 56" class="tv-console-svg" role="img" aria-label="' + label + '" ' +
      'fill="none">' + body + "</svg>";
  }

  /* ------------------------------------------------------------------ *
   * UI icons (24 x 24)
   * ------------------------------------------------------------------ */
  var icons = {
    // Luminous Smart TV emblem: glowing screen, four-point spark, stand.
    brand: icon(
      '<rect x="2.5" y="4.2" width="19" height="12.6" rx="3"/>' +
      '<path d="M8.4 20.4h7.2M12 16.8v3.6"/>' +
      '<path d="M12 6.4l1.5 3.2 3.3 1.4-3.3 1.4L12 15.6l-1.5-3.2-3.3-1.4 3.3-1.4z" fill="currentColor" stroke="none"/>' +
      '<circle cx="18.6" cy="7.2" r=".9" fill="currentColor" stroke="none"/>'
    ),

    home: icon(
      '<path d="M3.2 11.2 12 3.9l8.8 7.3"/>' +
      '<path d="M5.6 9.6v8.6a1.4 1.4 0 0 0 1.4 1.4h3V15h4v4.6h3a1.4 1.4 0 0 0 1.4-1.4V9.6"/>'
    ),

    // Film strip with play head — "cinema / screening room".
    cinema: icon(
      '<rect x="3" y="4" width="18" height="16" rx="2.6"/>' +
      '<path d="M7 4v2.4M12 4v2.4M17 4v2.4M7 17.6V20M12 17.6V20M17 17.6V20" stroke-width="2"/>' +
      '<path d="M10.2 8.9 15 12l-4.8 3.1z" fill="currentColor" stroke="none"/>'
    ),

    // Stacked movie cards with play head — "movie library".
    movies: icon(
      '<rect x="3" y="6.6" width="14.6" height="13.4" rx="2.6"/>' +
      '<path d="M7.2 3.8h10.6A2.6 2.6 0 0 1 20.4 6.4v9.8"/>' +
      '<path d="m8.2 10.3 5.2 3-5.2 3z" fill="currentColor" stroke="none"/>'
    ),

    // Gamepad — "console hall".
    consoles: icon(
      '<path d="M8.2 7.6h7.6c2.7 0 4.9 2.1 5.1 4.8l.3 3.3a2.3 2.3 0 0 1-4 1.8l-1.9-2H8.7l-1.9 2a2.3 2.3 0 0 1-4-1.8l.3-3.3c.2-2.7 2.4-4.8 5.1-4.8Z"/>' +
      '<path d="M7.3 11.1v2.6M6 12.4h2.6"/>' +
      '<circle cx="15.6" cy="11.5" r=".95" fill="currentColor" stroke="none"/>' +
      '<circle cx="17.6" cy="13.3" r=".95" fill="currentColor" stroke="none"/>' +
      '<circle cx="13.6" cy="13.3" r=".95" fill="currentColor" stroke="none"/>' +
      '<circle cx="15.6" cy="15.1" r=".95" fill="currentColor" stroke="none"/>'
    ),

    // Two people, one joining — "invite companion".
    invite: icon(
      '<circle cx="8.6" cy="8.6" r="3"/>' +
      '<path d="M2.8 19.6c.4-3.3 2.5-5.1 5.8-5.1s5.4 1.8 5.8 5.1"/>' +
      '<circle cx="16.6" cy="9.4" r="2.4"/>' +
      '<path d="M15.8 14.7c2.8.2 4.6 1.9 5.2 4.7"/>'
    ),

    // Notebook with bookmark ribbon — "watch diary".
    diary: icon(
      '<path d="M5.2 4.8A1.8 1.8 0 0 1 7 3h10.8A1.2 1.2 0 0 1 19 4.2v15.6a1.2 1.2 0 0 1-1.2 1.2H7a1.8 1.8 0 0 1-1.8-1.8z"/>' +
      '<path d="M5.2 17.4h13.6"/>' +
      '<path d="M9.2 3v6.2l2.1-1.5 2.1 1.5V3"/>' +
      '<path d="M9.6 12.8h5.6"/>'
    ),

    // Eight-tooth cog — "settings".
    settings: icon(
      '<circle cx="12" cy="12" r="3.3"/>' +
      '<path d="M12 2.9v2.5M12 18.6v2.5M2.9 12h2.5M18.6 12h2.5M5.56 5.56l1.77 1.77M16.67 16.67l1.77 1.77M18.44 5.56l-1.77 1.77M7.33 16.67l-1.77 1.77" stroke-width="2"/>'
    ),

    // Cast screen — "import movie".
    cast: icon(
      '<path d="M3 6.4A1.9 1.9 0 0 1 4.9 4.5h14.2A1.9 1.9 0 0 1 21 6.4v11.2a1.9 1.9 0 0 1-1.9 1.9h-6.3"/>' +
      '<path d="M3 11.4a9.6 9.6 0 0 1 9.6 9.6"/>' +
      '<path d="M3 15.4a5.6 5.6 0 0 1 5.6 5.6"/>' +
      '<circle cx="3.5" cy="20.5" r="1.1" fill="currentColor" stroke="none"/>'
    ),

    // Little antenna TV with a friendly face — "pet watches solo".
    assistant: icon(
      '<rect x="3" y="6.4" width="18" height="12.8" rx="3.2"/>' +
      '<path d="M12 6.4V4.2M12 4.2 8.9 3M12 4.2 15.1 3"/>' +
      '<circle cx="8.9" cy="11.8" r="1.2" fill="currentColor" stroke="none"/>' +
      '<circle cx="15.1" cy="11.8" r="1.2" fill="currentColor" stroke="none"/>' +
      '<path d="M8.8 14.9c1.1 1.4 5.3 1.4 6.4 0"/>' +
      '<path d="M8.6 21.4h6.8"/>'
    ),

    // Film reel — "media library".
    media: icon(
      '<circle cx="12" cy="12" r="8.6"/>' +
      '<circle cx="12" cy="12" r="1.7" fill="currentColor" stroke="none"/>' +
      '<circle cx="12" cy="7.3" r="1.5"/>' +
      '<circle cx="16.1" cy="14.4" r="1.5"/>' +
      '<circle cx="7.9" cy="14.4" r="1.5"/>'
    ),

    // Framed landscape — "TV wallpaper".
    wallpaper: icon(
      '<rect x="3" y="4.4" width="18" height="15.2" rx="2.8"/>' +
      '<circle cx="8.3" cy="9.5" r="1.6"/>' +
      '<path d="m3.6 17.2 4.8-4.5 3.6 3.4 3.1-2.9 5.3 4.8"/>'
    ),

    // HDMI connector silhouette.
    hdmi: icon(
      '<path d="M5.4 6.4h13.2l2.2 3.2v2.2a2 2 0 0 1-2 2H16v1.9H8v-1.9H5.2a2 2 0 0 1-2-2V9.6z"/>' +
      '<path d="M8.2 10v2.2M11 10v2.2M13 10v2.2M15.8 10v2.2" stroke-width="1.6"/>'
    ),

    // Heart — "friends".
    friends: icon(
      '<path d="M12 20.3 4.8 13a4.3 4.3 0 0 1 0-6.1 4.3 4.3 0 0 1 6.1 0l1.1 1.1 1.1-1.1a4.3 4.3 0 0 1 6.1 0 4.3 4.3 0 0 1 0 6.1z"/>' +
      '<path d="M8.3 8.9a1.9 1.9 0 0 0-1.3.6"/>'
    ),

    // Wi-Fi arcs + dot — "signal".
    wifi: icon(
      '<path d="M2.9 8.7a13.2 13.2 0 0 1 18.2 0M6.1 12.2a8.7 8.7 0 0 1 11.8 0M9.2 15.6a4.3 4.3 0 0 1 5.6 0"/>' +
      '<circle cx="12" cy="19.1" r="1.3" fill="currentColor" stroke="none"/>'
    ),

    // Shopping bag — "console store".
    store: icon(
      '<path d="M4.6 8.2h14.8l1 10.9a1.6 1.6 0 0 1-1.6 1.7H5.2a1.6 1.6 0 0 1-1.6-1.7z"/>' +
      '<path d="M8.4 10.4V7.2a3.6 3.6 0 0 1 7.2 0v3.2"/>'
    ),

    // Solid play triangle.
    play: icon(
      '<path d="M7.2 4.7v14.6a.9.9 0 0 0 1.4.8l11-7.3a.9.9 0 0 0 0-1.6l-11-7.3a.9.9 0 0 0-1.4.8z" fill="currentColor" stroke="none"/>'
    ),

    // Padlock — "locked / not owned".
    lock: icon(
      '<rect x="4.6" y="10.4" width="14.8" height="10.2" rx="2.6"/>' +
      '<path d="M8 10.4V8a4 4 0 0 1 8 0v2.4"/>' +
      '<circle cx="12" cy="15.1" r="1.4" fill="currentColor" stroke="none"/>' +
      '<path d="M12 16.2v2"/>'
    ),

    // Trophy cup — "achievements / play history".
    trophy: icon(
      '<path d="M7.6 4h8.8v5.6a4.4 4.4 0 0 1-8.8 0z"/>' +
      '<path d="M7.6 5.9H4.3v1.5a3 3 0 0 0 3.1 3M16.4 5.9h3.3v1.5a3 3 0 0 1-3.1 3"/>' +
      '<path d="M12 14v3.5M8.4 20.4h7.2M9.8 17.5h4.4"/>'
    ),

    // Plus sign — "add".
    plus: icon(
      '<path d="M12 5v14M5 12h14" stroke-width="2"/>'
    )
  };

  // Aliases used by tv_ui.js tile keys (import = cast, pet = assistant).
  icons["import"] = icons.cast;
  icons.pet = icons.assistant;

  /* ------------------------------------------------------------------ *
   * Console hardware emblems (80 x 56)
   * ------------------------------------------------------------------ */
  var consoles = {
    // Nintendo Switch style: coral-red left Joy-Con, neon-blue right Joy-Con, dark tablet between.
    ns: consoleArt("Nintendo Switch",
      '<ellipse cx="40" cy="51.8" rx="27" ry="2.6" fill="#000" opacity=".22"/>' +
      // Left Joy-Con (coral red): stick on top, directional buttons below.
      '<rect x="9" y="7" width="13" height="41" rx="6.5" fill="#e60012"/>' +
      '<rect x="10.6" y="8.6" width="3.4" height="37.8" rx="1.7" fill="#fff" opacity=".16"/>' +
      '<circle cx="16.4" cy="18.6" r="3.4" fill="#262b36"/>' +
      '<circle cx="16.4" cy="18.6" r="1.4" fill="#3c4352"/>' +
      '<circle cx="16.4" cy="29.4" r="1.5" fill="#262b36"/>' +
      '<circle cx="16.4" cy="35.6" r="1.5" fill="#262b36"/>' +
      '<circle cx="13.3" cy="32.5" r="1.5" fill="#262b36"/>' +
      '<circle cx="19.5" cy="32.5" r="1.5" fill="#262b36"/>' +
      '<rect x="14.8" y="41.4" width="3.2" height="1.4" rx=".7" fill="#262b36"/>' +
      // Tablet body + dark glass screen + diagonal sheen.
      '<rect x="24" y="7" width="32" height="41" rx="5" fill="#1b202b"/>' +
      '<rect x="27" y="10" width="26" height="35" rx="3" fill="#0c1220"/>' +
      '<path d="M27 13a3 3 0 0 1 3-3h9L27 22z" fill="#fff" opacity=".08"/>' +
      '<rect x="34.5" y="45.2" width="11" height="1.6" rx=".8" fill="#2c3342"/>' +
      // Right Joy-Con (neon blue): ABXY cluster on top, stick below.
      '<rect x="58" y="7" width="13" height="41" rx="6.5" fill="#00c3e3"/>' +
      '<rect x="59.6" y="8.6" width="3.4" height="37.8" rx="1.7" fill="#fff" opacity=".2"/>' +
      '<circle cx="64.6" cy="29.2" r="3.4" fill="#262b36"/>' +
      '<circle cx="64.6" cy="29.2" r="1.4" fill="#3c4352"/>' +
      '<circle cx="64.6" cy="15.6" r="1.5" fill="#262b36"/>' +
      '<circle cx="64.6" cy="21.6" r="1.5" fill="#262b36"/>' +
      '<circle cx="61.6" cy="18.6" r="1.5" fill="#262b36"/>' +
      '<circle cx="67.6" cy="18.6" r="1.5" fill="#262b36"/>' +
      '<circle cx="64.6" cy="42.6" r="1.6" fill="#262b36"/>'
    ),

    // PlayStation 5 style: two curved white wings, matte black core, glowing blue light strip.
    ps: consoleArt("PlayStation 5",
      '<ellipse cx="40" cy="51.6" rx="25" ry="2.6" fill="#000" opacity=".24"/>' +
      '<ellipse cx="40" cy="28.5" rx="15" ry="21" fill="#0070d1" opacity=".16"/>' +
      // Left white wing + cool edge shading.
      '<path d="M35 4.2C23 6.4 12.5 15.8 12.5 28.8c0 10.8 6.9 18 17.9 21.8l3.4-5.8c-7.4-2.8-11.2-8.2-11.2-15.6 0-9.4 5-17.6 14-20.8z" fill="#f5f8fc"/>' +
      '<path d="M35 4.2C23 6.4 12.5 15.8 12.5 28.8c0 10.8 6.9 18 17.9 21.8l.8-1.4c-10.6-3.8-16.8-10.8-16.8-20.4 0-12.2 9.6-21 21-23.4z" fill="#d5dfec"/>' +
      // Right white wing + cool edge shading.
      '<path d="M45 4.2C57 6.4 67.5 15.8 67.5 28.8c0 10.8-6.9 18-17.9 21.8l-3.4-5.8c7.4-2.8 11.2-8.2 11.2-15.6 0-9.4-5-17.6-14-20.8z" fill="#e8eef6"/>' +
      '<path d="M45 4.2C57 6.4 67.5 15.8 67.5 28.8c0 10.8-6.9 18-17.9 21.8l-.8-1.4c10.6-3.8 16.8-10.8 16.8-20.4 0-12.2-9.6-21-21-23.4z" fill="#c9d4e3"/>' +
      // Matte black core.
      '<rect x="31.5" y="6.5" width="17" height="43" rx="6" fill="#11151d"/>' +
      '<rect x="34" y="8.2" width="12" height="2.4" rx="1.2" fill="#fff" opacity=".07"/>' +
      // Glowing PlayStation-blue light strip.
      '<rect x="37.4" y="10" width="5.2" height="27" rx="2.6" fill="#0070d1" opacity=".5"/>' +
      '<rect x="39.2" y="11.5" width="1.6" height="24" rx=".8" fill="#5ea8ff"/>' +
      '<rect x="39.6" y="13" width=".8" height="15" rx=".4" fill="#d6ecff"/>' +
      // Tiny face-button glyphs: triangle, circle, cross, square.
      '<path d="M35.4 39.9l1.5 2.6h-3z" stroke="#8ea3be" stroke-width=".8" stroke-linejoin="round"/>' +
      '<circle cx="39" cy="41.2" r="1.35" stroke="#8ea3be" stroke-width=".8"/>' +
      '<path d="M41.5 40.1l2.2 2.2M43.7 40.1l-2.2 2.2" stroke="#8ea3be" stroke-width=".8" stroke-linecap="round"/>' +
      '<rect x="44.6" y="40" width="2.4" height="2.4" rx=".4" stroke="#8ea3be" stroke-width=".8"/>'
    ),

    // Xbox Series X style: matte black monolith, glowing neon-green top vent, subtle X emblem.
    xbox: consoleArt("Xbox Series X",
      '<ellipse cx="40" cy="51" rx="22" ry="2.6" fill="#000" opacity=".24"/>' +
      '<ellipse cx="39" cy="48.6" rx="15" ry="2" fill="#107c10" opacity=".4"/>' +
      // Top cap with glowing vent.
      '<rect x="25.5" y="4.6" width="27" height="11.6" rx="4.6" fill="#1c212a"/>' +
      '<ellipse cx="39" cy="9.6" rx="10.2" ry="3.1" fill="#107c10" opacity=".75"/>' +
      '<ellipse cx="39" cy="9.6" rx="7.6" ry="2" fill="#52d14a" opacity=".95"/>' +
      '<ellipse cx="39" cy="9.6" rx="4.6" ry="1" fill="#d8ffd2"/>' +
      '<path d="M32.2 9.6h13.6M34.4 8.2h9.2M34.4 11h9.2" stroke="#0c2a0c" stroke-width=".8" stroke-linecap="round" opacity=".55"/>' +
      // Neon-green seam between cap and body.
      '<rect x="26.5" y="15.6" width="25" height="2.6" rx="1.3" fill="#107c10" opacity=".45"/>' +
      '<rect x="27.5" y="16.4" width="23" height="1" rx=".5" fill="#52d14a"/>' +
      // Matte black monolith body.
      '<rect x="25.5" y="17.6" width="27" height="30.4" rx="3.8" fill="#14171d"/>' +
      '<rect x="26.2" y="18.4" width="1.6" height="28.8" rx=".8" fill="#fff" opacity=".09"/>' +
      '<rect x="50.4" y="18.8" width="1.4" height="28" rx=".7" fill="#000" opacity=".5"/>' +
      // Subtle X emblem.
      '<circle cx="39" cy="31.4" r="8.2" fill="#0c0f14" stroke="#2d3542" stroke-width=".9"/>' +
      '<circle cx="39" cy="31.4" r="8.2" stroke="#52d14a" stroke-width=".9" opacity=".35"/>' +
      '<path d="M35.1 27.4c2.7 2.9 5.2 5.7 7.8 8.6M42.9 27.4c-2.7 2.9-5.2 5.7-7.8 8.6" stroke="#e2f6e0" stroke-width="2.1" stroke-linecap="round"/>' +
      // Power LED.
      '<circle cx="48" cy="44" r="2.8" fill="#52d14a" opacity=".25"/>' +
      '<circle cx="48" cy="44" r="1.25" fill="#52d14a"/>'
    )
  };

  /* ------------------------------------------------------------------ *
   * Brand palette (used by tv_ui.js / tv_theme.css accents)
   * ------------------------------------------------------------------ */
  var brandColors = {
    ns: { primary: "#e60012", accent: "#00c3e3", glow: "rgba(230,0,18,.35)", label: "Switch (NS)" },
    ps: { primary: "#0070d1", accent: "#5ea8ff", glow: "rgba(0,112,209,.35)", label: "PlayStation 5" },
    xbox: { primary: "#107c10", accent: "#52d14a", glow: "rgba(16,124,16,.35)", label: "Xbox Series X" }
  };

  root.cityLifeTvAssets = { icons: icons, consoles: consoles, brandColors: brandColors };

  if (typeof module === "object" && module && module.exports) {
    module.exports = root.cityLifeTvAssets;
  }
})(typeof window !== "undefined" ? window : globalThis);
