/* ============================================================================
   NutriStreak by NutritionHeal — High-Fidelity Canvas Renderer & Photo Composer
   Single rendering source of truth for:
     - Daily card previews
     - Overall Nutrition Journey graph
     - Genuine transparent PNG downloads (1x & 2x)
     - Local browser-side photo overlay composition (zero server upload)
   ============================================================================ */
window.NutriStreakRenderer = (function () {
  const FORMATS = {
    story: {
      id: 'story',
      label: 'Instagram Story',
      ratio: '9:16',
      width: 1080,
      height: 1920,
      layout: 'compact',
      offsetY: 148,
      padX: 108,
    },
    portrait: {
      id: 'portrait',
      label: 'Portrait',
      ratio: '4:5',
      width: 1080,
      height: 1350,
      layout: 'compact',
      offsetY: 30,
      padX: 108,
    },
    compact_square: {
      id: 'compact_square',
      label: 'Compact Square',
      ratio: '1:1',
      width: 1080,
      height: 1080,
      layout: 'compact',
      offsetY: 20,
      padX: 108,
    },
    full_square: {
      id: 'full_square',
      label: 'Full Square',
      ratio: '1:1',
      width: 1080,
      height: 1080,
      layout: 'full_square',
      offsetY: 0,
      padX: 52,
    },
    landscape: {
      id: 'landscape',
      label: 'Landscape (Preview)',
      ratio: '16:9',
      width: 1920,
      height: 1080,
      layout: 'landscape',
      offsetY: 24,
      padX: 140,
    },
  };

  let logoImgPromise = null;
  function loadLogo() {
    if (!logoImgPromise) {
      logoImgPromise = new Promise((resolve) => {
        const img = new Image();
        img.crossOrigin = 'anonymous';
        img.onload = () => resolve(img);
        img.onerror = () => resolve(null);
        img.src = '/static/img/logo-mark-official.png';
      });
    }
    return logoImgPromise;
  }

  async function ensureAssetsReady() {
    if (document.fonts && document.fonts.ready) {
      try {
        await document.fonts.ready;
      } catch (_) {}
    }
    return await loadLogo();
  }

  function hexToRgb(hex) {
    const clean = String(hex || '#22c55e').replace('#', '');
    const n = parseInt(clean.length === 3 ? clean.replace(/(.)/g, '$1$1') : clean, 16);
    return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
  }

  // Exclusive 5-colour NutriStreak spectrum ramp:
  // Cyan (#00D9EF) -> Green (#39DF78) -> Yellow (#F4CF45) -> Orange (#F49B38) -> Red (#F34B50)
  // Interpolating strictly along this ordered ramp guarantees ZERO dark blue, purple, pink, or muddy shades.
  const PALETTE_RAMP = [
    [0, 217, 239],   // 0: #00D9EF Cyan
    [57, 223, 120],  // 1: #39DF78 Green
    [244, 207, 69],  // 2: #F4CF45 Yellow
    [244, 155, 56],  // 3: #F49B38 Orange
    [243, 75, 80],   // 4: #F34B50 Red
  ];
  const PALETTE_IDX = {
    '#00D9EF': 0,
    '#39DF78': 1,
    '#F4CF45': 2,
    '#F49B38': 3,
    '#F34B50': 4,
  };

  function sampleRamp(pos) {
    const clamped = Math.max(0, Math.min(PALETTE_RAMP.length - 1, pos));
    const lo = Math.floor(clamped);
    const hi = Math.min(PALETTE_RAMP.length - 1, lo + 1);
    const f = clamped - lo;
    const a = PALETTE_RAMP[lo];
    const b = PALETTE_RAMP[hi];
    const r = Math.round(a[0] + (b[0] - a[0]) * f);
    const g = Math.round(a[1] + (b[1] - a[1]) * f);
    const bl = Math.round(a[2] + (b[2] - a[2]) * f);
    return `rgb(${r},${g},${bl})`;
  }

  function lerpColor(hexA, hexB, t) {
    const u = Math.max(0, Math.min(1, t));
    const kA = String(hexA || '').trim().toUpperCase();
    const kB = String(hexB || '').trim().toUpperCase();
    if (kA in PALETTE_IDX && kB in PALETTE_IDX) {
      // Smooth ease-in-out curve for broad, natural colour transitions along the exact 5-colour ramp
      const smoothU = u * u * (3 - 2 * u);
      const pos = PALETTE_IDX[kA] + (PALETTE_IDX[kB] - PALETTE_IDX[kA]) * smoothU;
      return sampleRamp(pos);
    }
    const a = hexToRgb(hexA);
    const b = hexToRgb(hexB);
    const r = Math.round(a[0] + (b[0] - a[0]) * u);
    const g = Math.round(a[1] + (b[1] - a[1]) * u);
    const bl = Math.round(a[2] + (b[2] - a[2]) * u);
    return `rgb(${r},${g},${bl})`;
  }

  function fmtKcal(v) {
    const n = Math.max(0, Math.round(Number(v) || 0));
    return n.toLocaleString('en-US');
  }

  function fmtMacro(v) {
    const n = Math.max(0, Number(v) || 0);
    const s = n >= 100 ? String(Math.round(n)) : n.toFixed(1).replace(/\.0$/, '');
    return `${s} g`;
  }

  function sampleColorStops(stops, u) {
    if (!stops || !stops.length) return '#94a3b8';
    const t = Math.max(0, Math.min(1, u));
    if (stops.length === 1 || t <= stops[0].t) return stops[0].color || '#94a3b8';
    const last = stops[stops.length - 1];
    if (t >= last.t) return last.color || '#94a3b8';
    for (let i = 0; i < stops.length - 1; i++) {
      const a = stops[i];
      const b = stops[i + 1];
      if (t >= a.t && t <= b.t) {
        const span = Math.max(1e-5, b.t - a.t);
        return lerpColor(a.color, b.color, (t - a.t) / span);
      }
    }
    return last.color || '#94a3b8';
  }

  /* Fritsch-Carlson monotone cubic Hermite interpolation (smooth artistic curve, zero sharp corners) */
  function buildSmoothSamples(points, colorStops, x0, x1, yBottom, yTop, totalSamples) {
    const hasStops = Array.isArray(colorStops) && colorStops.length > 0;
    const pts = (points && points.length ? points : [
      { x: 0, y: 0.4, color: '#94a3b8' },
      { x: 1, y: 0.6, color: '#94a3b8' },
    ]).map(p => ({
      nx: Math.max(0, Math.min(1, Number(p.x) || 0)),
      x: x0 + Math.max(0, Math.min(1, Number(p.x) || 0)) * (x1 - x0),
      y: yBottom - Math.max(0, Math.min(1, Number(p.y) || 0)) * (yBottom - yTop),
      color: p.color || '#94a3b8',
    }));

    const n = pts.length;
    if (n === 1) {
      pts.push({ nx: 1, x: x1, y: pts[0].y, color: pts[0].color });
    }
    const mCount = pts.length;
    const dx = [];
    const dy = [];
    const slope = [];
    for (let i = 0; i < mCount - 1; i++) {
      const dxi = Math.max(1e-3, pts[i + 1].x - pts[i].x);
      const dyi = pts[i + 1].y - pts[i].y;
      dx.push(dxi);
      dy.push(dyi);
      slope.push(dyi / dxi);
    }
    const tangents = new Array(mCount).fill(0);
    tangents[0] = slope[0];
    tangents[mCount - 1] = slope[mCount - 2];
    for (let i = 1; i < mCount - 1; i++) {
      if (slope[i - 1] * slope[i] <= 0) {
        tangents[i] = 0;
      } else {
        tangents[i] = (slope[i - 1] + slope[i]) / 2;
      }
    }
    for (let i = 0; i < mCount - 1; i++) {
      if (Math.abs(slope[i]) < 1e-6) {
        tangents[i] = 0;
        tangents[i + 1] = 0;
      } else {
        const a = tangents[i] / slope[i];
        const b = tangents[i + 1] / slope[i];
        const s = a * a + b * b;
        if (s > 9) {
          const tau = 3 / Math.sqrt(s);
          tangents[i] = tau * a * slope[i];
          tangents[i + 1] = tau * b * slope[i];
        }
      }
    }

    const samples = [];
    const segSamples = Math.max(18, Math.round((totalSamples || 180) / (mCount - 1)));
    for (let i = 0; i < mCount - 1; i++) {
      const p0 = pts[i], p1 = pts[i + 1], h = dx[i];
      for (let j = 0; j < segSamples; j++) {
        const t = j / segSamples;
        const t2 = t * t, t3 = t2 * t;
        const h00 = 2 * t3 - 3 * t2 + 1;
        const h10 = t3 - 2 * t2 + t;
        const h01 = -2 * t3 + 3 * t2;
        const h11 = t3 - t2;
        const nx = p0.nx + t * (p1.nx - p0.nx);
        samples.push({
          x: p0.x + t * h,
          y: h00 * p0.y + h10 * h * tangents[i] + h01 * p1.y + h11 * h * tangents[i + 1],
          color: hasStops ? sampleColorStops(colorStops, nx) : lerpColor(p0.color, p1.color, t),
        });
      }
    }
    const endColor = hasStops ? sampleColorStops(colorStops, 1) : pts[mCount - 1].color;
    const startColor = hasStops ? sampleColorStops(colorStops, 0) : pts[0].color;
    samples.push({ x: pts[mCount - 1].x, y: pts[mCount - 1].y, color: endColor });
    return {
      samples,
      startPt: { x: pts[0].x, y: pts[0].y, color: startColor },
      endPt: { x: pts[mCount - 1].x, y: pts[mCount - 1].y, color: endColor },
    };
  }

  function drawMulticolorCurve(ctx, points, colorStops, x0, x1, yBottom, yTop, strokeW, markerR, markerBorder) {
    const { samples, startPt, endPt } = buildSmoothSamples(points, colorStops, x0, x1, yBottom, yTop, 220);
    ctx.save();
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';

    // Pass 1: Minimal, restrained halo (~80% glow reduction vs original neon pass)
    ctx.save();
    ctx.globalAlpha = 0.08;
    ctx.lineWidth = strokeW * 1.12;
    ctx.shadowBlur = strokeW * 0.25;
    for (let i = 0; i < samples.length - 1; i++) {
      const a = samples[i];
      const b = samples[i + 1];
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.shadowColor = a.color;
      ctx.strokeStyle = a.color;
      ctx.stroke();
    }
    ctx.restore();

    // Pass 2: Crisp, clean core stroke with smooth colour transitions
    ctx.shadowBlur = 0;
    ctx.lineWidth = strokeW;
    for (let i = 0; i < samples.length - 1; i++) {
      const a = samples[i];
      const b = samples[i + 1];
      ctx.beginPath();
      ctx.moveTo(a.x, a.y);
      ctx.lineTo(b.x, b.y);
      ctx.strokeStyle = a.color;
      ctx.stroke();
    }

    // Crisp circular endpoint markers (actual endpoint colour fill + clean white ring, restrained glow)
    [startPt, endPt].forEach(pt => {
      ctx.save();
      ctx.beginPath();
      ctx.arc(pt.x, pt.y, markerR, 0, Math.PI * 2);
      ctx.shadowColor = pt.color;
      ctx.shadowBlur = strokeW * 0.16;
      ctx.fillStyle = pt.color;
      ctx.fill();
      ctx.shadowBlur = 0;
      ctx.lineWidth = markerBorder;
      ctx.strokeStyle = '#ffffff';
      ctx.stroke();
      ctx.restore();
    });
    ctx.restore();
  }

  /* Render "NutriStreak" bold italic wordmark with genuine transparent horizontal speed-cuts */
  function drawWordmark(ctx, x, y, fontSize) {
    const offW = Math.ceil(fontSize * 7.8);
    const offH = Math.ceil(fontSize * 1.45);
    const off = document.createElement('canvas');
    off.width = offW;
    off.height = offH;
    const octx = off.getContext('2d');
    const baseY = Math.round(fontSize * 1.04);

    octx.font = `italic 800 ${fontSize}px "Plus Jakarta Sans", "Poppins", "Arial Black", sans-serif`;
    octx.textBaseline = 'alphabetic';
    octx.textAlign = 'left';

    octx.fillStyle = '#ffffff';
    octx.fillText('Nutri', 4, baseY);
    const nutriW = octx.measureText('Nutri').width;

    octx.fillStyle = '#9ef01a';
    octx.fillText('Streak', 4 + nutriW - fontSize * 0.02, baseY);

    // Crisp horizontal speed-cut slices (destination-out -> genuine transparency)
    octx.globalCompositeOperation = 'destination-out';
    const cutH = Math.max(2, fontSize * 0.048);
    octx.fillRect(0, baseY - fontSize * 0.27, offW, cutH);
    octx.fillRect(0, baseY - fontSize * 0.14, offW, cutH * 0.85);
    octx.globalCompositeOperation = 'source-over';

    ctx.drawImage(off, x - 4, y - baseY);
  }

  function drawDayBadge(ctx, rightX, topY, dayNumOrLabel, badgeH, fontSize, maxWidth) {
    const label = typeof dayNumOrLabel === 'string' ? dayNumOrLabel : `Day ${dayNumOrLabel}`;
    ctx.save();
    let fs = fontSize;
    ctx.font = `800 ${fs}px "Plus Jakarta Sans", "Poppins", sans-serif`;
    let txtW = ctx.measureText(label).width;
    const padX = Math.round(badgeH * 0.42);
    if (maxWidth && txtW + padX * 2 > maxWidth) {
      fs = Math.max(20, Math.floor(fs * ((maxWidth - padX * 2) / Math.max(1, txtW))));
      ctx.font = `800 ${fs}px "Plus Jakarta Sans", "Poppins", sans-serif`;
      txtW = ctx.measureText(label).width;
    }
    const badgeW = Math.max(Math.round(badgeH * 2.2), Math.ceil(txtW + padX * 2));
    const x = rightX - badgeW;
    const r = badgeH / 2;

    ctx.beginPath();
    ctx.moveTo(x + r, topY);
    ctx.lineTo(x + badgeW - r, topY);
    ctx.arcTo(x + badgeW, topY, x + badgeW, topY + r, r);
    ctx.arcTo(x + badgeW, topY + badgeH, x + badgeW - r, topY + badgeH, r);
    ctx.lineTo(x + r, topY + badgeH);
    ctx.arcTo(x, topY + badgeH, x, topY + r, r);
    ctx.arcTo(x, topY, x + r, topY, r);
    ctx.closePath();
    ctx.fillStyle = '#9ef01a';
    ctx.fill();

    ctx.fillStyle = '#0a140a';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, x + badgeW / 2, topY + badgeH / 2 + 1);
    ctx.restore();
  }

  function drawBranding(ctx, logoImg, rightX, baselineY, fontSize, logoH) {
    ctx.save();
    ctx.font = `600 ${fontSize}px "Poppins", "Plus Jakarta Sans", sans-serif`;
    ctx.fillStyle = '#ffffff';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'alphabetic';
    const text = 'by NutritionHeal';
    const textW = ctx.measureText(text).width;
    ctx.fillText(text, rightX, baselineY);

    if (logoImg && logoImg.naturalWidth > 0) {
      const aspect = logoImg.naturalWidth / logoImg.naturalHeight;
      const lw = logoH * aspect;
      const lx = rightX - textW - lw - Math.round(fontSize * 0.42);
      const ly = baselineY - logoH * 0.78;
      ctx.drawImage(logoImg, lx, ly, lw, logoH);
    }
    ctx.restore();
  }

  function getOverlayBounds(formatId) {
    const fmt = FORMATS[formatId] || FORMATS.full_square;
    if (fmt.layout === 'full_square') {
      return { minY: -16, maxY: 28, defaultY: 0, bandH: 980 };
    }
    if (fmt.layout === 'landscape') {
      return { minY: 24, maxY: fmt.height - 570, defaultY: fmt.offsetY, bandH: 546 };
    }
    // compact layouts: story (1920), portrait (1350), compact_square (1080)
    const minY = fmt.id === 'story' ? 48 : 20;
    const maxY = Math.max(minY, fmt.height - 555);
    return { minY, maxY, defaultY: fmt.offsetY, bandH: 525 };
  }

  function resolveOverlayY(formatId, overlayPos) {
    const b = getOverlayBounds(formatId);
    if (overlayPos === null || overlayPos === undefined || Number.isNaN(Number(overlayPos))) {
      return b.defaultY;
    }
    const t = Math.max(0, Math.min(1, Number(overlayPos)));
    return Math.round(b.minY + t * (b.maxY - b.minY));
  }

  function drawTemplateContent(ctx, data, fmt, logoImg, overlayPos) {
    const W = fmt.width;
    const rightX = W - fmt.padX;
    const leftX = fmt.padX;
    const isOverall = !!data.is_overall;
    const badgeVal = isOverall ? (data.badge_label || `${data.total_active_days || 1} Days Completed`) : (data.day_number || 1);
    const caption = isOverall ? (data.caption || 'kcal fuelled overall') : 'kcal fuelled today';
    const stops = data.color_stops || null;
    const kcalStr = fmtKcal(data.kcal);
    const proStr = fmtMacro(data.protein);
    const carbStr = fmtMacro(data.carbs);
    const fatStr = fmtMacro(data.fats);
    const topY = resolveOverlayY(fmt.id, overlayPos);

    if (fmt.layout === 'full_square') {
      // Exact Full Square (1:1, 1080 x 1080) matching finalized template
      const dy = topY;
      ctx.save();
      ctx.translate(0, dy);
      ctx.save();
      ctx.font = `700 32px "Poppins", "Plus Jakarta Sans", sans-serif`;
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'alphabetic';
      ctx.fillText('nutritionheal.onrender.com', rightX, 66);
      ctx.restore();

      drawWordmark(ctx, leftX, 178, isOverall ? 82 : 92);
      drawDayBadge(ctx, rightX, 106, badgeVal, 76, isOverall ? 34 : 44, isOverall ? 410 : 320);

      // Calories block (auto-scale slightly for 5+ digits)
      const kcalFs = kcalStr.length >= 7 ? 118 : (kcalStr.length >= 6 ? 132 : 162);
      ctx.save();
      ctx.font = `800 ${kcalFs}px "Plus Jakarta Sans", "Poppins", sans-serif`;
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'alphabetic';
      ctx.fillText(kcalStr, leftX, 356);

      ctx.font = `500 42px "Poppins", "Plus Jakarta Sans", sans-serif`;
      ctx.fillStyle = 'rgba(255,255,255,0.94)';
      ctx.fillText(caption, leftX + 2, 412);
      ctx.restore();

      if (isOverall) {
        // Overall Nutrition Journey template: NO Protein, Carbs, or Fats — bold centered neon curve
        drawMulticolorCurve(ctx, data.curve, stops, leftX + 24, rightX - 24, 808, 558, 17, 19, 6);
      } else {
        // Daily NutriStreak template: smooth neon curve + 3 macro columns
        drawMulticolorCurve(ctx, data.curve, stops, leftX + 24, rightX - 24, 678, 520, 16, 18, 6);

        const cols = [
          { x: W * 0.185, val: proStr, lbl: 'Protein' },
          { x: W * 0.50, val: carbStr, lbl: 'Carbs' },
          { x: W * 0.815, val: fatStr, lbl: 'Fats' },
        ];
        ctx.save();
        ctx.textAlign = 'center';
        ctx.textBaseline = 'alphabetic';
        cols.forEach(col => {
          ctx.font = `800 74px "Plus Jakarta Sans", "Poppins", sans-serif`;
          ctx.fillStyle = '#ffffff';
          ctx.fillText(col.val, col.x, 824);
          ctx.font = `500 38px "Poppins", "Plus Jakarta Sans", sans-serif`;
          ctx.fillStyle = 'rgba(255,255,255,0.92)';
          ctx.fillText(col.lbl, col.x, 876);
        });
        ctx.restore();
      }

      drawBranding(ctx, logoImg, rightX, 1018, 36, 56);
      ctx.restore();
      return;
    }

    if (fmt.layout === 'landscape') {
      // Clean Landscape (16:9, 1920 x 1080) preview using identical NutriStreak visual identity
      const top = topY;
      ctx.save();
      ctx.font = `700 30px "Poppins", "Plus Jakarta Sans", sans-serif`;
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'right';
      ctx.textBaseline = 'alphabetic';
      ctx.fillText('nutritionheal.onrender.com', rightX, top + 58);
      ctx.restore();

      drawWordmark(ctx, leftX, top + 148, 86);
      drawDayBadge(ctx, rightX, top + 84, badgeVal, 70, isOverall ? 34 : 38, 480);

      const kcalFs = kcalStr.length >= 7 ? 104 : (kcalStr.length >= 6 ? 112 : 132);
      ctx.save();
      ctx.font = `800 ${kcalFs}px "Plus Jakarta Sans", "Poppins", sans-serif`;
      ctx.fillStyle = '#ffffff';
      ctx.textAlign = 'left';
      ctx.textBaseline = 'alphabetic';
      ctx.fillText(kcalStr, leftX, top + 286);

      ctx.font = `500 34px "Poppins", "Plus Jakarta Sans", sans-serif`;
      ctx.fillStyle = 'rgba(255,255,255,0.94)';
      ctx.fillText(caption, leftX + 2, top + 332);
      ctx.restore();

      if (!isOverall) {
        const mCols = [
          { x: W * 0.56, val: proStr, lbl: 'Protein' },
          { x: W * 0.72, val: carbStr, lbl: 'Carbs' },
          { x: W * 0.87, val: fatStr, lbl: 'Fats' },
        ];
        ctx.save();
        ctx.textAlign = 'center';
        ctx.textBaseline = 'alphabetic';
        mCols.forEach(col => {
          ctx.font = `800 58px "Plus Jakarta Sans", "Poppins", sans-serif`;
          ctx.fillStyle = '#ffffff';
          ctx.fillText(col.val, col.x, top + 258);
          ctx.font = `500 30px "Poppins", "Plus Jakarta Sans", sans-serif`;
          ctx.fillStyle = 'rgba(255,255,255,0.9)';
          ctx.fillText(col.lbl, col.x, top + 302);
        });
        ctx.restore();
      }

      drawMulticolorCurve(ctx, data.curve, stops, leftX + 20, rightX - 20, top + 462, top + 372, 13, 15, 5);
      drawBranding(ctx, logoImg, rightX, top + 534, 32, 48);
      return;
    }

    // Compact Upper-Band Layout: Compact Square (1:1), Portrait (4:5), Instagram Story (9:16)
    const top = topY;
    ctx.save();
    ctx.font = `700 28px "Poppins", "Plus Jakarta Sans", sans-serif`;
    ctx.fillStyle = '#ffffff';
    ctx.textAlign = 'right';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText('nutritionheal.onrender.com', rightX, top + 52);
    ctx.restore();

    drawWordmark(ctx, leftX, top + 140, isOverall ? 68 : 74);
    drawDayBadge(ctx, rightX, top + 78, badgeVal, 64, isOverall ? 28 : 36, isOverall ? 375 : 280);

    // Row 2: Calories left (+ 3 inline macro columns right for daily templates only)
    const kcalFs = kcalStr.length >= 7 ? 82 : (kcalStr.length >= 6 ? 88 : 106);
    ctx.save();
    ctx.font = `800 ${kcalFs}px "Plus Jakarta Sans", "Poppins", sans-serif`;
    ctx.fillStyle = '#ffffff';
    ctx.textAlign = 'left';
    ctx.textBaseline = 'alphabetic';
    ctx.fillText(kcalStr, leftX, top + 276);

    ctx.font = `500 29px "Poppins", "Plus Jakarta Sans", sans-serif`;
    ctx.fillStyle = 'rgba(255,255,255,0.94)';
    ctx.fillText(caption, leftX + 2, top + 314);
    ctx.restore();

    if (!isOverall) {
      const mCols = [
        { x: leftX + 448, val: proStr, lbl: 'Protein' },
        { x: leftX + 626, val: carbStr, lbl: 'Carbs' },
        { x: leftX + 802, val: fatStr, lbl: 'Fats' },
      ];
      ctx.save();
      ctx.textAlign = 'center';
      ctx.textBaseline = 'alphabetic';
      mCols.forEach(col => {
        ctx.font = `800 46px "Plus Jakarta Sans", "Poppins", sans-serif`;
        ctx.fillStyle = '#ffffff';
        ctx.fillText(col.val, col.x, top + 256);
        ctx.font = `500 26px "Poppins", "Plus Jakarta Sans", sans-serif`;
        ctx.fillStyle = 'rgba(255,255,255,0.92)';
        ctx.fillText(col.lbl, col.x, top + 296);
      });
      ctx.restore();
    }

    // Row 3: Sleek neon multicoloured curve
    drawMulticolorCurve(ctx, data.curve, stops, leftX + 22, rightX - 22, top + 436, top + 356, 12, 15, 5);

    // Row 4: Official logo + "by NutritionHeal" right-aligned below curve
    drawBranding(ctx, logoImg, rightX, top + 510, 30, 46);
  }

  function getOverlayBox(formatId) {
    const fmt = FORMATS[formatId] || FORMATS.full_square;
    if (fmt.layout === 'full_square') {
      return { x: 24, y: 20, w: fmt.width - 48, h: fmt.height - 32 };
    }
    if (fmt.layout === 'landscape') {
      return { x: fmt.padX - 24, y: fmt.offsetY + 12, w: fmt.width - (fmt.padX - 24) * 2, h: 552 };
    }
    // compact: story, portrait, compact_square
    return { x: fmt.padX - 24, y: fmt.offsetY + 12, w: fmt.width - (fmt.padX - 24) * 2, h: 528 };
  }

  function defaultOverlayTransform(formatId) {
    const box = getOverlayBox(formatId);
    return {
      cx: box.x + box.w / 2,
      cy: box.y + box.h / 2,
      scale: 1,
      rotation: 0, // degrees
    };
  }

  function getOverlayHandlePoints(formatId, ovTransform) {
    const box = getOverlayBox(formatId);
    const tr = ovTransform || defaultOverlayTransform(formatId);
    const hw = (box.w * tr.scale) / 2;
    const hh = (box.h * tr.scale) / 2;
    const rad = ((tr.rotation || 0) * Math.PI) / 180;
    const cos = Math.cos(rad);
    const sin = Math.sin(rad);
    const rotPt = (lx, ly) => ({
      x: tr.cx + lx * cos - ly * sin,
      y: tr.cy + lx * sin + ly * cos,
    });
    return {
      box,
      tr,
      corners: [rotPt(-hw, -hh), rotPt(hw, -hh), rotPt(hw, hh), rotPt(-hw, hh)],
      resizeHandle: rotPt(hw, hh),
      rotateHandle: rotPt(0, -hh - 48),
      topCenter: rotPt(0, -hh),
    };
  }

  function drawEditorGuides(ctx, fmt, ovTransform, activeGuides) {
    const hp = getOverlayHandlePoints(fmt.id, ovTransform);
    ctx.save();

    // Smart alignment guides (shown while snapping/dragging on preview ONLY)
    if (activeGuides) {
      ctx.save();
      ctx.setLineDash([14, 10]);
      ctx.lineWidth = 3;
      ctx.strokeStyle = 'rgba(158, 240, 26, 0.92)';
      if (activeGuides.cx) {
        ctx.beginPath();
        ctx.moveTo(fmt.width / 2, 0);
        ctx.lineTo(fmt.width / 2, fmt.height);
        ctx.stroke();
      }
      if (activeGuides.cy) {
        ctx.beginPath();
        ctx.moveTo(0, fmt.height / 2);
        ctx.lineTo(fmt.width, fmt.height / 2);
        ctx.stroke();
      }
      ctx.restore();
    }

    // Subtle dashed selection frame around NutriStreak overlay
    const c = hp.corners;
    ctx.beginPath();
    ctx.moveTo(c[0].x, c[0].y);
    ctx.lineTo(c[1].x, c[1].y);
    ctx.lineTo(c[2].x, c[2].y);
    ctx.lineTo(c[3].x, c[3].y);
    ctx.closePath();
    ctx.setLineDash([12, 8]);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.85)';
    ctx.stroke();
    ctx.setLineDash([]);

    // Stem + Rotation handle (top-center)
    ctx.beginPath();
    ctx.moveTo(hp.topCenter.x, hp.topCenter.y);
    ctx.lineTo(hp.rotateHandle.x, hp.rotateHandle.y);
    ctx.lineWidth = 3;
    ctx.strokeStyle = 'rgba(255, 255, 255, 0.88)';
    ctx.stroke();

    ctx.beginPath();
    ctx.arc(hp.rotateHandle.x, hp.rotateHandle.y, 20, 0, Math.PI * 2);
    ctx.fillStyle = '#188a1c';
    ctx.fill();
    ctx.lineWidth = 4;
    ctx.strokeStyle = '#ffffff';
    ctx.stroke();

    // Corner Resize handle (bottom-right)
    ctx.beginPath();
    ctx.arc(hp.resizeHandle.x, hp.resizeHandle.y, 22, 0, Math.PI * 2);
    ctx.fillStyle = '#9ef01a';
    ctx.fill();
    ctx.lineWidth = 4;
    ctx.strokeStyle = '#ffffff';
    ctx.stroke();

    ctx.restore();
  }

  async function renderTemplateToCanvas(canvas, data, formatId, opts) {
    const fmt = FORMATS[formatId] || FORMATS.full_square;
    const cfg = Object.assign(
      {
        scale: 1,
        background: null,
        photo: null,
        photoTransform: null,
        overlayPos: null,
        overlayTransform: null,
        showGuides: false,
        activeGuides: null,
      },
      opts || {}
    );
    const logoImg = await ensureAssetsReady();

    canvas.width = Math.round(fmt.width * cfg.scale);
    canvas.height = Math.round(fmt.height * cfg.scale);
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, canvas.width, canvas.height);

    ctx.save();
    ctx.scale(cfg.scale, cfg.scale);

    // Background: transparent (for PNG export), solid dark (for preview card), or personal photo
    if (cfg.photo && cfg.photo.naturalWidth > 0) {
      const tr = cfg.photoTransform || { zoom: 1, panX: 0, panY: 0 };
      const coverScale = Math.max(fmt.width / cfg.photo.naturalWidth, fmt.height / cfg.photo.naturalHeight);
      const drawW = cfg.photo.naturalWidth * coverScale * Math.max(1, tr.zoom || 1);
      const drawH = cfg.photo.naturalHeight * coverScale * Math.max(1, tr.zoom || 1);
      const maxPanX = Math.max(0, (drawW - fmt.width) / 2);
      const maxPanY = Math.max(0, (drawH - fmt.height) / 2);
      const offX = (fmt.width - drawW) / 2 + Math.max(-maxPanX, Math.min(maxPanX, tr.panX || 0));
      const offY = (fmt.height - drawH) / 2 + Math.max(-maxPanY, Math.min(maxPanY, tr.panY || 0));
      ctx.drawImage(cfg.photo, offX, offY, drawW, drawH);

      // Render crisp full-resolution NutriStreak overlay to an offscreen canvas so 2D drag, scale & rotation are 100% distortion-free
      const ovOff = document.createElement('canvas');
      ovOff.width = fmt.width;
      ovOff.height = fmt.height;
      const octx = ovOff.getContext('2d');
      drawTemplateContent(octx, data, fmt, logoImg, null);

      const box = getOverlayBox(fmt.id);
      const ovTr = cfg.overlayTransform || defaultOverlayTransform(fmt.id);
      const rad = ((ovTr.rotation || 0) * Math.PI) / 180;
      const sc = Math.max(0.45, Math.min(1.25, Number(ovTr.scale) || 1));

      ctx.save();
      ctx.translate(ovTr.cx, ovTr.cy);
      ctx.rotate(rad);
      ctx.scale(sc, sc);

      // Subtle localized soft backdrop glow behind overlay for legibility on bright photos
      const gRad = Math.max(box.w, box.h) * 0.65;
      const lg = ctx.createRadialGradient(0, 0, gRad * 0.15, 0, 0, gRad);
      lg.addColorStop(0, 'rgba(0,0,0,0.24)');
      lg.addColorStop(1, 'rgba(0,0,0,0)');
      ctx.fillStyle = lg;
      ctx.fillRect(-box.w * 0.58, -box.h * 0.58, box.w * 1.16, box.h * 1.16);

      ctx.drawImage(ovOff, box.x, box.y, box.w, box.h, -box.w / 2, -box.h / 2, box.w, box.h);
      ctx.restore();

      if (cfg.showGuides) {
        drawEditorGuides(ctx, fmt, ovTr, cfg.activeGuides);
      }
      ctx.restore();
      return canvas;
    }

    if (cfg.background) {
      ctx.fillStyle = cfg.background;
      ctx.fillRect(0, 0, fmt.width, fmt.height);
    }

    drawTemplateContent(ctx, data, fmt, logoImg, cfg.overlayPos);
    ctx.restore();
    return canvas;
  }

  /* Overall Nutrition Journey Graph helper (for standalone curve rendering if needed) */
  async function renderJourneyCanvas(canvas, journeyCurve, colorStops) {
    await ensureAssetsReady();
    const W = 960;
    const H = 220;
    canvas.width = W;
    canvas.height = H;
    const ctx = canvas.getContext('2d');
    ctx.clearRect(0, 0, W, H);
    drawMulticolorCurve(ctx, journeyCurve, colorStops || null, 44, W - 44, H - 36, 36, 12, 13, 4.5);
    return canvas;
  }

  async function exportTransparentPngBlob(data, formatId, scale) {
    const off = document.createElement('canvas');
    await renderTemplateToCanvas(off, data, formatId, { scale: scale || 1, background: null });
    return new Promise((resolve) => off.toBlob(resolve, 'image/png'));
  }

  async function exportPhotoOverlayBlob(data, formatId, photoImg, photoTransform, scale, overlayPos, overlayTransform) {
    const off = document.createElement('canvas');
    await renderTemplateToCanvas(off, data, formatId, {
      scale: scale || 1,
      photo: photoImg,
      photoTransform,
      overlayPos,
      overlayTransform: overlayTransform || defaultOverlayTransform(formatId),
      showGuides: false,
    });
    return new Promise((resolve) => off.toBlob(resolve, 'image/png'));
  }

  return {
    FORMATS,
    getOverlayBounds,
    getOverlayBox,
    defaultOverlayTransform,
    getOverlayHandlePoints,
    renderTemplateToCanvas,
    renderJourneyCanvas,
    exportTransparentPngBlob,
    exportPhotoOverlayBlob,
    ensureAssetsReady,
  };
})();
