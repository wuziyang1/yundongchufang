/* 报告展示规则。标准对数视力表 GB 11533—2011，远视力分级按学校筛查口径。 */
(function (root) {
  const chartSource = {
    title: 'GB/T 11533—2011《标准对数视力表》',
    url: 'https://www.gzzoc.org.cn/sites/zoc.live1.sysucloud2.sysu.edu.cn/files/2025-10/biaozhunduishushilibiao-2011.pdf'
  };
  // 依照标准表4、表7的行值对应，保留原始记录，不使用近视度数。
  const decimals = [0.05, 0.06, 0.08, 0.1, 0.12, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1, 1.2, 1.5, 2];
  function vision(raw, near, age) {
    const text = String(raw ?? '').trim();
    const sources = [chartSource];
    const base = {
      sources,
      basis: near
        ? '按 GB/T 11533—2011 第3.2条，以小数记录1.0（五分记录5.0）作为正常视力参考值。达到该值显示“达到参考值”，低于该值显示“低于参考值”。此处采用参考值比较，不对近视力划分轻、中、重度。第3.3、5.1.2条规定标准近视力检查距离为25 cm，其他距离的结果应按第5.5条校正后再比较。档案数值按体检报告已记录的视力值处理，未采集检查距离；实际测量条件须以原报告为准。近视力指看近处的视力，不表示近视度数。'
        : '按学校视力筛查口径，6岁及以上远视力五分记录5.0及以上为达标，4.9为轻度视力不良，4.6至4.8为中度视力不良，4.5及以下为重度视力不良。小数记录按 GB/T 11533—2011 表7对应行值比较。该分级适用于裸眼远视力筛查，档案未注明裸眼或矫正状态时仅作数值参考，以原报告为准。标签不代表近视诊断。'
    };
    const result = (label, tone, extra = {}) => ({ ...base, label, tone, ...extra });
    if (!text) return result('未提供', 'neutral', { basis: '没有有效视力记录，暂不评价。' });
    if (age != null && String(age).trim() !== '' && Number(age) < 6) {
      return result('需按年龄评价', 'neutral', { basis: '当前学生不足6岁，需结合年龄与专业检查评价，暂不套用学龄学生的参考标签。' });
    }
    if (!/^\d+(\.\d+)?$/.test(text)) {
      return result('待核对记录', 'neutral', { basis: '当前记录不能识别为标准五分或小数视力值。请核对原报告，近视度数、J字号等不能直接使用本规则。' });
    }
    const n = Number(text);
    let log, scale;
    if (n >= 3.7 && n <= 5.3 && Math.abs(n * 10 - Math.round(n * 10)) < 1e-6) {
      log = Math.round(n * 10); scale = '五分记录';
    } else {
      const index = decimals.findIndex(v => Math.abs(n - v) < 1e-6);
      if (index < 0) return result('待核对视力表', 'neutral', { basis: '当前数值未匹配标准视力表的行值。请核对原报告使用的视力表和记录方式，暂不自动分级。' });
      log = 37 + index; scale = '小数记录';
    }
    if (near) {
      return result(log >= 50 ? '达到参考值' : '低于参考值', log >= 50 ? 'good' : 'attention', { scale });
    }
    if (log >= 50) return result('视力达标', 'good', { scale });
    if (log === 49) return result('轻度视力不良', 'attention', { scale });
    if (log >= 46) return result('中度视力不良', 'attention', { scale });
    return result('重度视力不良', 'low', { scale });
  }
  function schoolStage(grade) {
    const g = String(grade || '').trim();
    if (/高中|高[一二三123]|十[一二]?年级|1[012]年级/.test(g)) return 'senior';
    if (/初中|初[一二三123]|[七八九789]年级/.test(g)) return 'junior';
    if (/小学|^[一二三四五六1-6]年级$/.test(g)) return 'primary';
    return '';
  }
  function estimate(score) {
    if (score == null || !Number.isFinite(Number(score)) || Number(score) < 0) return null;
    return [[80,10],[75,8.5],[70,8],[65,7.5],[60,7],[0,5.5]].find(([min]) => Number(score) >= min)[1];
  }
  root.ProfileRules = { vision, schoolStage, estimate };
  if (typeof module !== 'undefined') module.exports = root.ProfileRules;
})(typeof window === 'undefined' ? globalThis : window);
