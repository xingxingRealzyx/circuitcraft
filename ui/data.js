'use strict';
// Convert solver records to named series. Axes are kept in SI and never
// interpolated. AC phase, magnitude and real/imaginary JSON share raw samples.
const Results = (() => {
  const labels = {
    op: ['工作点', 'OP'],
    dc: ['直流', 'DC'],
    ac: ['交流', 'AC'],
    tran: ['瞬态', 'Transient'],
    noise: ['噪声', 'Noise'],
    mixed: ['混合信号', 'Mixed'],
    study: ['工况', 'Study'],
    periodic: ['稳态周期', 'Last cycle'],
    spectrum: ['频谱', 'Spectrum'],
    stability: ['环路', 'Loop'],
    logic: ['逻辑', 'Logic'],
  };
  const axes = {
    op: ['', 'OP'],
    dc: ['V', 'source_V'],
    ac: ['Hz', 'frequency_Hz'],
    noise: ['Hz', 'frequency_Hz'],
    spectrum: ['Hz', 'frequency_Hz'],
    stability: ['Hz', 'frequency_Hz'],
    study: ['', 'case'],
    logic: ['s', 'time_s'],
  };
  const metric = (zh, en, n, unit = '') => [zh, en, n, unit];
  function series(name, unit, values, meta = {}) {
    return { name, unit, values, ...meta };
  }
  function frame(kind, x, lines, more = {}) {
    const [unit, header] = axes[kind] || ['s', 'time_s'];
    if (!x?.length || !lines.length || lines.some((s) => s.values.length !== x.length))
      throw Error('Invalid ' + kind + ' axis');
    return {
      kind,
      x,
      lines,
      unit,
      header,
      log: ['ac', 'noise', 'stability'].includes(kind),
      metrics: [],
      ...more,
    };
  }
  function ports(report) {
    return [
      ['V', report.voltages_v],
      ['A', report.currents_a],
    ].flatMap(([unit, group]) =>
      Object.entries(group || {})
        .sort(([a], [b]) => {
          const rank = (n) => (n.includes(':') ? 3 : /^(out|reset|sampled)$/i.test(n) ? 0 : 1);
          return rank(a) - rank(b);
        })
        .map(([id, v]) =>
          series((unit === 'V' ? 'V' : 'I') + '(' + id + ')', unit, v, {
            id,
            probe: unit === 'V' ? 'voltage' : 'current',
          }),
        ),
    );
  }
  function noise(a) {
    const lines = [series('V(' + a.output + ')', 'V/√Hz', a.output_v_per_sqrt_hz)];
    if (Array.isArray(a.input_per_sqrt_hz))
      lines.push(series(a.source, a.input_unit + '/√Hz', a.input_per_sqrt_hz));
    return frame('noise', a.frequency_hz, lines, {
      metrics: [
        metric('输出 RMS', 'Output RMS', a.output_rms_v, 'V'),
        metric('等效输入', 'Input RMS', a.input_rms, a.input_unit),
        ...[...a.contributions]
          .sort((a, b) => b.output_rms_v - a.output_rms_v)
          .slice(0, 6)
          .map((c) => metric(c.element, c.element, c.output_rms_v, 'V')),
      ],
      warnings: a.warnings,
    });
  }
  function analyses(d) {
    return d.analyses.map((a) =>
      a.kind === 'noise'
        ? noise(a)
        : frame(a.kind, a.time_s || a.frequency_hz || a.values || [0], ports(a), {
            source: a.source,
            ...(a.kind === 'dc' && a.unit === 'A' ? { header: 'source_A', unit: 'A' } : {}),
          }),
    );
  }
  // Trace stores its provenance in its check, and study embeds the nominal result.
  function verify(command, answer, result) {
    const sig = command === 'trace' ? result.check : result;
    const version = command === 'study' ? result.nominal?.version : sig?.version;
    const kind = command === 'solve' ? 'result' : command;
    return (
      result.format === 'circuitcraft.' + kind + '/1' &&
      !!answer.version &&
      version === answer.version &&
      /^[a-f0-9]{64}$/.test(answer.digest) &&
      sig?.input_sha256 === answer.digest
    );
  }
  function views(d) {
    const m = metric;
    switch (d.format) {
      case 'circuitcraft.probes/1': {
        const a = d.result;
        return [
          frame(
            a.kind,
            a.axis,
            ['voltage', 'current']
              .filter((k) => d.probes[k])
              .map((probe) => {
                const id = d.probes[probe],
                  v = probe === 'voltage';
                return series((v ? 'V' : 'I') + '(' + id + ')', v ? 'V' : 'A', a[probe], { id, probe });
              }),
            {
              metrics: [
                m('来源', 'Source', 'PCBCraft'),
                m('修订', 'Revision', d.revision),
                m('只读', 'Read only', d.fingerprint.slice(0, 10)),
              ],
            },
          ),
        ];
      }
      case 'circuitcraft.result/1':
        return analyses(d);
      case 'circuitcraft.trace/1':
        return [
          frame('tran', d.time_s, ports(d), {
            extrema: d.extrema,
            metrics: [
              m('积分', 'Integrator', d.check.integration),
              m('时间网格', 'Grid points', d.check.grid_samples || d.time_s.length),
              m('保存点数', 'Stored', d.time_s.length),
            ],
          }),
        ];
      case 'circuitcraft.mixed/1': {
        const rows = [],
          signals = ports(d);
        const stats = d.capture?.comparison;
        const decimated = d.capture?.stride > 1 && d.capture.window_ticks > d.tick_indices.length;
        const metrics = stats
          ? [
              m('周期重复', 'Cycle repeat', stats.passed ? 'repeat_ok' : 'repeat_fail'),
              m('对比拍数', 'Compared ticks', stats.compared_ticks),
              m('数字失配', 'Logic mismatches', stats.digital_mismatches),
              m('首次失配拍', 'First mismatch', stats.first_digital_mismatch),
              m('最大电压差', 'Max ΔV', stats.voltage?.delta, 'V'),
              m('最大电流差', 'Max ΔI', stats.current?.delta, 'A'),
            ]
          : [];
        if (signals.length)
          rows.push(
            frame('mixed', d.time_s, signals, {
              extrema: d.capture?.extrema,
              metrics: [
                ...metrics,
                m('时钟沿', 'Clock edges', d.capture?.clock_ticks ?? d.tick_indices.length),
              ],
            }),
          );
        const logic = Object.entries(d.digital).map(([id, values]) =>
          series(id, 'logic', values.map(Number)),
        );
        if (logic.length && d.tick_indices.length)
          rows.push(
            frame(
              'logic',
              d.tick_indices.map((i) => d.time_s[i]),
              logic,
              {
                ticks: d.capture?.tick_numbers,
                activity: d.capture?.activity,
                decimated,
                metrics: decimated
                  ? [
                      ...metrics,
                      m(
                        '保存时钟沿',
                        'Stored edges',
                        d.tick_indices.length + ' / ' + d.capture.window_ticks,
                      ),
                      m('抽取间隔', 'Stride', d.capture.stride),
                    ]
                  : metrics,
              },
            ),
          );
        return rows;
      }
      case 'circuitcraft.spectrum/1': {
        const q = d.quality,
          h = d.harmonics,
          imd = d.intermodulation,
          metrics = [
            m('采样率', 'Sample rate', d.sample_rate_hz, 'Hz'),
            m('分辨率', 'Bin width', d.bin_hz, 'Hz'),
            m('窗口', 'Window', d.window),
            m('有效值', 'RMS', d.rms, d.unit),
          ];
        if (h) metrics.push(m('谐波失真', 'THD', h.thd_percent, '%'));
        if (q)
          metrics.push(
            m('信噪失真比', 'SINAD', q.sinad_db, 'dB'),
            m('有效位数', 'ENOB', q.enob_bits, 'bit'),
            m('THD+N', 'THD+N', q.thdn_percent, '%'),
            m('带内 SINAD', 'Band SINAD', q.in_band?.sinad_db, 'dB'),
            m('过量程', 'Overrange', q.overrange_samples),
          );
        if (imd)
          metrics.push(
            m('总互调', 'IMD', imd.imd_percent, '%'),
            m('近端 IM3', 'IM3', imd.worst_close_in_im3_dbc, 'dBc'),
            ...imd.products.map((p) => m(p.name, p.name, p.dbc, 'dBc')),
          );
        const peak = d.bins.map((b) => b.peak);
        const max = peak.reduce((k, v, i) => (i > 0 && (k === 0 || v > peak[k]) ? i : k), 0);
        metrics.unshift(m('非直流主峰', 'Peak (AC)', d.bins[max].frequency_hz, 'Hz'));
        return [
          frame(
            'spectrum',
            d.bins.map((b) => b.frequency_hz),
            [
              series('FFT', '' + d.unit, peak),
              series(
                'Phase',
                '°',
                d.bins.map((b) => b.phase_deg),
              ),
            ],
            {
              source: JSON.stringify([
                d.source?.kind,
                d.source?.target,
                d.source?.reference,
                d.probe,
                d.window,
                d.samples,
              ]),
              metrics,
              peak: max,
              warnings: d.warnings,
            },
          ),
        ];
      }
      case 'circuitcraft.study/1': {
        const s = d.study_result,
          unit = s.unit,
          summary = s.summary;
        const metrics = [
          m('标称', 'Nominal', s.nominal, unit),
          m('最小', 'Minimum', summary.min, unit),
          m('最大', 'Maximum', summary.max, unit),
          m('均值', 'Mean', summary.mean, unit),
          m('通过', 'Passed', summary.passed == null ? null : summary.passed + ' / ' + s.rows.length),
          m('余量', 'Margin', s.worst_case?.margin, unit),
          m(
            '全温通过',
            'All temperatures',
            s.temperature_summary?.passed_at_all_temperatures == null
              ? null
              : s.temperature_summary.passed_at_all_temperatures +
                  ' / ' +
                  s.temperature_summary.combinations,
          ),
        ];
        const limits = [d.study.lower, d.study.upper].filter(Number.isFinite);
        return [
          frame(
            'study',
            s.rows.map((_, i) => i + 1),
            [
              series(
                d.target,
                unit,
                s.rows.map((r) => r.value),
              ),
            ],
            {
              source: studyKey(d.study),
              metrics,
              limits,
              study: d.study,
              rows: s.rows,
              peak: (s.worst_case?.limiting_row || 1) - 1,
            },
          ),
          ...analyses(d.nominal),
        ];
      }
      case 'circuitcraft.stability/1':
        return [
          frame(
            'stability',
            d.points.map((p) => p.frequency_hz),
            [
              series(
                'Gain',
                'dB',
                d.points.map((p) => p.gain_db),
              ),
              series(
                'Phase',
                '°',
                d.points.map((p) => p.phase_deg),
              ),
            ],
            {
              metrics: [
                m('相位裕度', 'Phase margin', d.minimum_phase_margin_deg, '°'),
                m('增益裕度', 'Gain margin', d.minimum_gain_margin_db, 'dB'),
                m('状态', 'State', d.status),
              ],
              warnings: d.warnings,
            },
          ),
        ];
      case 'circuitcraft.periodic/1': {
        const a = d.last_cycle;
        return [
          frame(
            'periodic',
            a.time_s,
            [
              series('V(' + d.voltage + ')', 'V', a.voltage_v),
              series('I(' + d.current + ')', 'A', a.current_a),
            ],
            {
              metrics: [
                m('判定', 'Status', d.status),
                m('周期', 'Period', d.period_s, 's'),
                m('均值', 'Mean', d.steady_state?.mean_v, 'V'),
                m('纹波', 'Ripple', d.steady_state?.ripple_v_pp, 'V'),
                m('峰值', 'Peak', d.peak_v, 'V'),
              ],
              warnings: d.violations,
            },
          ),
        ];
      }
      default:
        throw Error('Unsupported result format');
    }
  }
  // A shared row number does not imply a shared corner. Keep the sweep
  // definition, but ignore worker counts and the acceptance bounds.
  function studyKey(study) {
    const { workers, lower, upper, ...spec } = study;
    return JSON.stringify(spec);
  }
  function comparable(v, active, p) {
    return (
      p.kind === v.kind &&
      p.header === v.header &&
      p.source === v.source &&
      p.name === active.name &&
      p.unit === active.unit &&
      p.x.length === v.x.length &&
      p.x.every((x, k) => x === v.x[k])
    );
  }
  function diagnostic(error, english) {
    if (error === 'repeat_ok') return english ? 'Pass' : '通过';
    if (error === 'repeat_fail') return english ? 'Fail' : '超限';
    let s = error;
    try {
      s = JSON.parse(error).error || s;
    } catch {}
    if (english) return s;
    const line = s.match(/^line (\d+): (.*)/);
    if (line) s = line[2];
    const mapped = s
      .replace('unsupported number or suffix', '无法识别数值或单位')
      .replace('time_s must be strictly increasing and uniform', '采样间隔不均匀，请调整 A、B 游标范围。')
      .replace(
        /(\d+) off-grid source breakpoints excluded from the FFT. Reduce the transient output step to resolve fast edges./,
        'FFT 已排除 $1 个网格外的源折点。可减小瞬态步长以观察快速边沿。',
      )
      .replace(
        'Non-integer cycles cause FFT leakage. Harmonic amplitudes use a joint sinusoidal fit at the requested frequency.',
        '非整周期记录会造成频谱泄漏。谐波幅度按指定频率联合拟合。',
      )
      .replace('out_of_spec', '超限')
      .replace('peak_voltage', '电压峰值')
      .replace('peak_current', '电流峰值')
      .replace('margins_available', '已计算裕度')
      .replace('in_spec', '通过');
    return (line ? '第 ' + line[1] + ' 行 · ' : '') + mapped;
  }
  function guess(text) {
    if (!text.trimStart().startsWith('{')) return 'solve';
    const r = JSON.parse(text);
    if (r.source) return 'spectrum';
    if (r.study) return 'study';
    if (r.injection) return 'stability';
    if (r.registers || r.gates || r.outputs) return 'mixed';
    if (r.period_s) return 'periodic';
    return 'trace';
  }
  function value(z, phase = false) {
    if (Array.isArray(z)) return phase ? (Math.atan2(z[1], z[0]) * 180) / Math.PI : Math.hypot(...z);
    return Number.isFinite(z) ? z : null;
  }
  function quote(s) {
    return (
      '"' +
      String(s)
        .replace(/^[\s]*[=+@-]/, "'$&")
        .replaceAll('"', '""')
        .replace(/[\r\n]/g, ' ') +
      '"'
    );
  }
  function level(values, decibel, noDC) {
    return values.map((y, i) =>
      noDC && i === 0 ? null : decibel ? (y > 0 ? 20 * Math.log10(y) : null) : y,
    );
  }
  function csv(v, lines, phase) {
    const rows = [
      ['index', v.header, ...lines.map((l) => quote(l.name + ' (' + (phase ? '°' : l.unit) + ')'))],
    ];
    if (v.rows)
      rows[0].push(
        'pass',
        'temperature_C',
        ...v.study.parts.map((p) => quote(p.reference + ' ' + (p.parameter || 'SI'))),
      );
    if (v.ticks) rows[0].push('tick');
    v.x.forEach((x, i) => {
      const row = [i, x, ...lines.map((l) => value(l.values[i], phase))];
      if (v.rows) {
        const r = v.rows[i];
        row.push(r.pass, r.temperature_c, ...r.values_si);
      }
      if (v.ticks) row.push(v.ticks[i]);
      rows.push(row);
    });
    return rows.map((a) => a.join(',')).join('\r\n') + '\r\n';
  }
  return { verify, labels, comparable, views, value, csv, guess, level, diagnostic };
})();
