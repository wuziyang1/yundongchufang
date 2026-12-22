/* 首页：选一份学生档案，再去查看或生成档案理解报告、运动处方；录入档案不依赖所选的学生 */
(function () {
  const select = document.getElementById('student');
  const hint = document.getElementById('home-hint');
  const link = (id) => document.getElementById(id);

  /* 两份报告各有「查看」「生成」两个入口：查看读留档，生成带 run=1 进报告页后立即生成 */
  const reports = [
    {
      view: link('open-profile'),
      generate: link('generate-profile'),
      page: './profile',
      savedKey: 'has_profile',
      missing: '这名学生还没有档案理解报告，请先点「生成档案理解报告」。',
    },
    {
      view: link('open-prescription'),
      generate: link('generate-prescription'),
      page: './report',
      savedKey: 'has_prescription',
      missing: '这名学生还没有运动处方，请先点「生成运动处方」。',
    },
  ];
  const actions = reports.flatMap((r) => [r.view, r.generate]);

  // 有留档结果的学生，按学号索引；清单没读到时为 null，这时不知道谁有什么，「查看」都不拦
  let saved = {};

  function getJSON(url) {
    return fetch(url).then((res) => {
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return res.json();
    });
  }

  function hasSaved(id, key) {
    return !!(saved && saved[id] && saved[id][key]);
  }

  /* 下拉里带 ★ 的学生已有处方 */
  function fillStudents(students, wanted) {
    select.textContent = '';
    students.forEach((s) => {
      const option = document.createElement('option');
      option.value = s.student_id;
      option.textContent = (hasSaved(s.student_id, 'has_prescription') ? '★ ' : '')
        + `${s.name} · ${s.grade}${s.gender} · ${s.age}岁`;
      select.append(option);
    });
    const hit = students.find((s) => s.student_id === wanted) || students[0];
    select.value = hit ? hit.student_id : '';
    select.disabled = !students.length;
  }

  /* 所选学生变了：更新各入口的去向。每份报告各看各的留档：已有的「查看」是主按钮；
     还没有的「生成」是主按钮，「查看」显示成不可用 */
  function onSelect() {
    const id = select.value;
    hint.textContent = '';
    actions.forEach((a) => a.classList.toggle('waiting', !id));
    reports.forEach((r) => {
      const has = hasSaved(id, r.savedKey);
      r.view.classList.toggle('primary', has);
      r.generate.classList.toggle('primary', !!id && !has);
      r.view.classList.toggle('muted', !!id && !!saved && !has);
      if (!id) {
        r.view.removeAttribute('href');
        r.generate.removeAttribute('href');
        return;
      }
      const target = `${r.page}?id=${encodeURIComponent(id)}`;
      r.view.href = target;
      r.generate.href = `${target}&run=1`;
    });
  }

  async function load() {
    // 从报告页返回时带着学号（?id=），从浏览器历史返回时沿用上次选的
    const wanted = select.value || new URLSearchParams(location.search).get('id');
    try {
      const [students, results] = await Promise.all([
        getJSON('./api/v1/students'),
        getJSON('./api/v1/pregenerated').catch(() => null),
      ]);
      saved = null;
      if (results) {
        saved = {};
        (results.items || []).forEach((it) => { saved[it.student_id] = it; });
      }
      fillStudents(students, wanted);
      onSelect();
      if (!students.length) hint.textContent = '还没有学生档案，请先录入一份。';
    } catch (err) {
      select.textContent = '';
      select.append(new Option('档案读取失败', ''));
      select.disabled = true;
      onSelect();
      hint.textContent = '学生档案读取失败，请确认服务已启动后刷新页面。';
    }
  }

  select.addEventListener('change', onSelect);

  actions.forEach((a) => {
    a.addEventListener('click', (e) => {
      if (!a.classList.contains('waiting')) return;
      e.preventDefault();
      if (!hint.textContent) hint.textContent = '请先选择一份学生档案。';
    });
  });

  reports.forEach((r) => {
    r.view.addEventListener('click', (e) => {
      if (!r.view.classList.contains('muted')) return;
      e.preventDefault();
      hint.textContent = r.missing;
    });
  });

  // pageshow 在首次打开和从浏览器历史返回时都会触发：返回时重新读取，刚生成的结果才会显示出来
  window.addEventListener('pageshow', load);
})();
