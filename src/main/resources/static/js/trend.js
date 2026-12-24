// 팀 상세 "승패 마진 추이": 커서(또는 ← → 키)가 가까운 경기로 붙고, 그 경기의 실제 값을 보여 준다.
// 글자는 모두 textContent로 넣는다 (팀 이름 등 데이터를 HTML로 해석하지 않게).
(function () {
  const data = window.TREND;
  const fig = document.getElementById('trend-chart');
  if (!data || !fig || !data.points.length) return;
  const svg = fig.querySelector('svg');
  const plot = fig.querySelector('.tm-plot');
  const cross = fig.querySelector('.tm-cross');
  const dot = fig.querySelector('.tm-dot');
  const tip = fig.querySelector('.tm-tip');
  const value = tip.querySelector('.tm-tip-value');
  const game = tip.querySelector('.tm-tip-game');
  const match = tip.querySelector('.tm-tip-match');
  let current = -1;

  function show(i) {
    current = Math.max(0, Math.min(data.points.length - 1, i));
    const p = data.points[current];
    const box = svg.getBoundingClientRect(), base = plot.getBoundingClientRect();
    const sx = box.width / data.width, sy = box.height / data.height;
    const left = box.left - base.left + p.x * sx, top = box.top - base.top + p.y * sy;
    cross.setAttribute('x1', p.x);
    cross.setAttribute('x2', p.x);
    dot.style.transform = `translate(${left}px, ${top}px)`;
    value.textContent = `마진 ${p.margin}`;
    game.textContent = `${p.game}경기째 · ${p.date}`;
    match.textContent = `${p.opponent} ${p.score} ${p.result}`;
    tip.dataset.result = p.result;
    fig.classList.add('is-active');
    // 툴팁은 점 위쪽, 가장자리에서는 안쪽으로
    const w = tip.offsetWidth, plotW = plot.clientWidth;
    tip.style.left = Math.max(0, Math.min(plotW - w, left - w / 2)) + 'px';
    tip.style.top = Math.max(0, top - tip.offsetHeight - 14) + 'px';
  }

  function hide() {
    fig.classList.remove('is-active');
  }

  function nearest(clientX) {
    const box = svg.getBoundingClientRect();
    const x = (clientX - box.left) / box.width * data.width;
    let best = 0, dist = Infinity;
    data.points.forEach((p, i) => {
      const d = Math.abs(p.x - x);
      if (d < dist) { dist = d; best = i; }
    });
    return best;
  }

  svg.addEventListener('pointermove', e => show(nearest(e.clientX)));
  svg.addEventListener('pointerdown', e => show(nearest(e.clientX)));
  svg.addEventListener('pointerleave', () => { if (document.activeElement !== svg) hide(); });
  svg.addEventListener('focus', () => show(current < 0 ? data.points.length - 1 : current));
  svg.addEventListener('blur', hide);
  svg.addEventListener('keydown', e => {
    const step = e.shiftKey ? 10 : 1;
    if (e.key === 'ArrowLeft') { show(current - step); e.preventDefault(); }
    else if (e.key === 'ArrowRight') { show(current + step); e.preventDefault(); }
    else if (e.key === 'Home') { show(0); e.preventDefault(); }
    else if (e.key === 'End') { show(data.points.length - 1); e.preventDefault(); }
    else if (e.key === 'Escape') { svg.blur(); }
  });
  window.addEventListener('resize', () => { if (fig.classList.contains('is-active')) show(current); });
})();
