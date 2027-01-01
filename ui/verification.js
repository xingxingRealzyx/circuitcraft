'use strict';
// Verification is an optional second job. It owns neither the plotted solve
// nor the exported JSON. Only attach evidence for the exact primary solve.
const Verification = (() => {
  const count = (n) => Number.isSafeInteger(n) && n >= 0;
  const magnitude = (n) => Number.isFinite(n) && n >= 0;
  const status = (checked, skipped, violations) =>
    violations ? 'fail' : !checked ? 'not_checked' : skipped ? 'partial' : 'pass';

  function matches(doc, answer, solve, digest, views) {
    if (
      doc?.format !== 'circuitcraft.verification/1' ||
      doc.version !== solve.version || answer.version !== solve.version ||
      doc.input_sha256 !== solve.input_sha256 || answer.digest !== solve.input_sha256 ||
      !/^[a-f0-9]{64}$/.test(digest) || doc.result_sha256 !== digest ||
      doc.matrix?.backend !== solve.matrix.backend || doc.matrix.unknowns !== solve.matrix.unknowns ||
      !Array.isArray(doc.analyses) || !views.length || views.length !== doc.analyses.length
    ) return false;
    let checked = 0, skipped = 0, violations = 0;
    for (const [i, a] of doc.analyses.entries()) {
      const v = views[i];
      if (
        a?.index !== i || a.kind !== v.kind || a.samples !== v.x.length || a.axis_unit !== v.unit ||
        !Array.isArray(a.checks) || !a.checks.length ||
        !Array.isArray(a.diagnostics) || a.diagnostics.some((s) => typeof s !== 'string')
      ) return false;
      const ids = new Set();
      let total = 0, missing = 0, failed = 0;
      for (const c of a.checks) {
        if (
          typeof c?.id !== 'string' || !c.id || ids.has(c.id) || typeof c.unit !== 'string' ||
          !count(c.checked) || !count(c.skipped) || !count(c.violations) ||
          c.violations > c.checked || !(c.checked + c.skipped) ||
          c.status !== status(c.checked, c.skipped, c.violations)
        ) return false;
        ids.add(c.id);
        const reasons = Object.values(c.reasons ?? {});
        if (reasons.some((n) => !count(n)) || reasons.reduce((n, x) => n + x, 0) !== c.skipped)
          return false;
        const w = c.worst;
        if (c.checked) {
          if (
            typeof w?.probe !== 'string' || !count(w.sample) || w.sample >= a.samples ||
            w.at !== (a.kind === 'op' ? null : v.x[w.sample]) ||
            ![w.absolute_error, w.allowed_error].every((x) => magnitude(x) || (c.violations && x === null)) ||
            (!c.violations && w.absolute_error > w.allowed_error)
          ) return false;
        } else if (w !== null) return false;
        total += c.checked;
        missing += c.skipped;
        failed += c.violations;
      }
      if (a.status !== status(total, missing, failed)) return false;
      checked += total;
      skipped += missing;
      violations += failed;
    }
    return doc.checked === checked && doc.skipped === skipped && doc.violations === violations &&
      doc.status === status(checked, skipped, violations);
  }

  const labels = {
    pass: ['通过', 'Passed'],
    partial: ['部分覆盖', 'Partial coverage'],
    fail: ['存在超差', 'Out of tolerance'],
    not_checked: ['未核验', 'Not checked'],
    running: ['核验中…', 'Verifying…'],
    error: ['核验失败', 'Verification error'],
    cancelled: ['已取消', 'Cancelled'],
    kcl: ['节点电流守恒', 'Node balance · KCL'],
    constitutive_current: ['器件本构 · 电流', 'Current equation'],
    constitutive_voltage: ['器件本构 · 电压', 'Voltage equation'],
    refinement_voltage: ['细化步长 · 电压', 'Refined voltage'],
    refinement_current: ['细化步长 · 电流', 'Refined current'],
    refined_charge: ['电荷积分', 'Charge integral'],
    refined_flux: ['磁通积分', 'Flux integral'],
    backend_voltage: ['矩阵对照 · 电压', 'Matrix · voltage'],
    backend_current: ['矩阵对照 · 电流', 'Matrix · current'],
    backend_gain: ['矩阵对照 · 增益', 'Matrix · gain'],
    backend_input_density: ['矩阵对照 · 输入噪声', 'Matrix · input noise'],
    backend_output_density: ['矩阵对照 · 输出噪声', 'Matrix · output noise'],
    input_referred_noise: ['等效输入噪声', 'Input noise'],
    noise_contributions_rms: ['噪声均方根', 'RMS noise'],
    noise_model: ['噪声模型', 'Noise model'],
    matrix_comparison: ['矩阵交叉验证', 'Matrix comparison'],
    refinement: ['细化步长', 'Refinement'],
    sine_sampling: ['正弦采样', 'Sine sampling'],
    matching_probes_and_axes: ['探针与采样轴', 'Probes and axes'],
  };
  const reasons = {
    dense_limit: '矩阵规模超出稠密求解上限',
    comparison_solver_error: '对照求解器报错',
    refinement_unavailable: '细化计算未完成',
    possible_aliasing: '输出采样可能混叠',
    single_point: '只有一个频点',
    zero_gain: '增益为零',
    no_noise_generators: '没有可用噪声源',
    zero_bandwidth: '积分带宽为零',
    opamp_noise_unspecified: '未指定运放噪声参数',
    opamp_saturated: '运放饱和',
    mos_triode_approximation: 'MOS 线性区近似',
    mos_weak_inversion_noise_approximation: 'MOS 弱反型噪声近似',
    'KCL residual below branch current resolution': '支路电流分辨率不足',
    'base current unavailable': '缺少基极电流',
    'behavioral current model not independently checked': '行为电流模型未独立核验',
    'behavioral voltage model not independently checked': '行为电压模型未独立核验',
    'gate displacement current unavailable': '缺少栅极位移电流',
    'incomplete accepted step': '积分步信息不完整',
    'initial clamp current is private': '初始钳位电流未引出',
    'initial condition or ideal step': '初始条件或理想阶跃',
    'insufficient quadrature resolution': '积分分辨率不足',
    'internal amplifier state unavailable': '缺少放大器内部状态',
    'nonlinear device model not independently checked': '非线性器件模型未独立核验',
    'operating flux or history unavailable': '缺少工作点磁通或历史状态',
    'private branch current': '支路电流未引出',
    'private capacitor terminal': '电容端子未引出',
    'private control current': '控制电流未引出',
    'private control voltage': '控制电压未引出',
    'private inductor current': '电感电流未引出',
    'private resistor terminal': '电阻端子未引出',
    'second port current unavailable': '缺少第二端口电流',
    'storage integral outside numeric range': '储能积分超出数值范围',
    'terminal sample unavailable': '缺少端口采样值',
  };
  const label = (s) => Object.hasOwn(labels, s) ? t(...labels[s]) : s.replaceAll('_', ' ');
  const reason = (s) => t(Object.hasOwn(reasons, s) ? reasons[s] : diagnostic(s),
    s.replaceAll('_', ' '));
  const totals = (d) => [
    d.checked.toLocaleString('en-US') + t(' 项已检查', ' checked'),
    d.skipped.toLocaleString('en-US') + t(' 项跳过', ' skipped'),
    d.violations.toLocaleString('en-US') + t(' 项超差', ' failed'),
  ];

  // Only select a trace when the report names a matching physical quantity.
  // A voltage-defined branch e.g. VDD has no single voltage trace in general.
  function trace(c, view) {
    const probe = c.worst.probe;
    if (view.kind === 'noise') {
      if (c.id === 'backend_output_density') return 0;
      return ['input_referred_noise', 'backend_input_density'].includes(c.id)
        ? view.lines.findIndex((s) => s.name === probe) : -1;
    }
    const port = ['backend_voltage', 'refinement_voltage', 'kcl'].includes(c.id)
      ? 'voltage' : ['backend_current', 'refinement_current', 'constitutive_current', 'refined_charge']
        .includes(c.id) ? 'current' : null;
    return view.lines.findIndex((s) => s.id === probe && s.probe === port);
  }

  function item(c, view, locate) {
    const row = el('details');
    row.dataset.state = c.status;
    row.dataset.check = c.id;
    const title = el('summary');
    title.append(el('strong', label(c.id)), el('span', label(c.status), 'audit-status'));
    const counts = el('div', null, 'audit-counts');
    const values = totals(c);
    counts.append(el('span', values[0]));
    if (c.skipped) counts.append(el('span', values[1]));
    if (c.violations) counts.append(el('span', values[2]));
    row.append(title, counts);
    for (const [why, n] of Object.entries(c.reasons ?? {}))
      row.append(el('div', reason(why) + ' × ' + n, 'audit-note'));
    const w = c.worst;
    if (w) {
      const position = w.at === null ? '' : ' · #' + (w.sample + 1) + ' · ' + fmt(w.at, view.unit, 7);
      row.append(el('strong', t('最坏点 ', 'Worst ') + w.probe + position));
      for (const [key, value] of [[t('误差', 'Error'), w.absolute_error], [t('限值', 'Limit'), w.allowed_error]]) {
        const line = el('div', key, 'audit-value');
        const number = el('span', num(value) + ' ' + c.unit);
        number.title = value == null ? '—' : value + ' ' + c.unit;
        line.append(number);
        row.append(line);
      }
      const index = trace(c, view);
      if ((index >= 0 || w.at !== null) &&
          !['noise_contributions_rms', 'matching_probes_and_axes'].includes(c.id)) {
        const button = el('button', index >= 0 ? t('用游标 A 定位', 'Locate at A')
          : t('仅定位采样点 A', 'Locate sample A'));
        button.onclick = () => locate(index, w.sample);
        row.append(button);
      }
    }
    return row;
  }

  function render(job, view, page, locate, retry, cancel) {
    const body = $('auditBody');
    const same = job.view === view && job.state === body.dataset.state;
    const scroll = same ? body.scrollTop : 0;
    const expanded = new Set([...body.querySelectorAll('details[open]')].map((d) => d.dataset.check));
    body.replaceChildren();
    job.view = view;
    body.dataset.state = job.state;
    const overview = el('div', null, 'audit-overview');
    const title = el('b', label(job.state), 'audit-status');
    title.setAttribute('role', 'status');
    overview.append(title);
    body.append(overview);
    if (!job.data) {
      const running = job.state === 'running';
      const action = el('button', running ? t('取消核验', 'Cancel verification') : t('重新核验', 'Retry'));
      action.disabled = !!current && (!running || current.cancelled);
      action.onclick = running ? cancel : retry;
      if (job.message) overview.append(el('div', diagnostic(job.message)));
      else if (job.state === 'error')
        overview.append(el('div', t('核验报告与当前结果不符，请重新运行。', 'Report mismatch. Run again.')));
      else overview.append(el('div', t('原始波形仍可查看。', 'Your traces stay available.')));
      body.append(action);
      return;
    }
    const d = job.data;
    const [checked, skipped, violations] = totals(d);
    overview.append(el('div', checked), el('div', skipped + ' · ' + violations));
    const a = d.analyses[page];
    const backend = d.matrix.backend + (d.comparison_backend ? ' ↔ ' + d.comparison_backend : '');
    body.append(el('div', backend, 'audit-counts'));
    const heading = el('div', null, 'line');
    heading.dataset.state = a.status;
    heading.append(el('b', t(...Results.labels[view.kind])), el('span', label(a.status), 'audit-status'));
    body.append(heading);
    const counts = el('div', a.samples.toLocaleString('en-US') + t(' 个采样点', a.samples === 1 ? ' sample' : ' samples'), 'audit-counts');
    body.append(counts);
    const order = ['fail', 'partial', 'not_checked', 'pass'];
    const checks = [...a.checks].sort((x, y) => order.indexOf(x.status) - order.indexOf(y.status));
    for (const [i, c] of checks.entries()) {
      const row = item(c, view, locate);
      row.open = same ? expanded.has(c.id) : i === 0;
      body.append(row);
    }
    for (const message of a.diagnostics) body.append(el('div', reason(message), 'audit-note'));
    body.append(el('div', t('仅核验数值一致性，不评估模型精度。',
      'Numerical consistency only. Model accuracy is not assessed.'), 'audit-counts'));
    body.scrollTop = scroll;
  }
  return { matches, render, label };
})();
