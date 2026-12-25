const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const fs = require('node:fs');
const rules = require('../profile-rules.js');

test('远近视力的五分和小数记录具有一致标签', () => {
  for (const [log, decimal] of [[3.7,0.05],[4,0.1],[4.5,0.3],[4.6,0.4],[4.8,0.6],[4.9,0.8],[5,1],[5.1,1.2]]) {
    for (const near of [false, true]) {
      assert.equal(rules.vision(log,near,12).label, rules.vision(decimal,near,12).label);
    }
  }
  assert.equal(rules.vision('4.9',false,12).label, '轻度视力不良');
  assert.equal(rules.vision('4.6',false,12).label, '中度视力不良');
  assert.equal(rules.vision('4.5',false,12).label, '重度视力不良');
});

test('近视力参考值比较不套用远视力轻中重分级', () => {
  for (const value of [1,1.2,5,5.1]) assert.equal(rules.vision(value,true,12).label,'达到参考值');
  for (const value of [0.05,0.3,0.8,3.7,4.5,4.9]) assert.equal(rules.vision(value,true,12).label,'低于参考值');
  const near = rules.vision(1,true,12);
  assert.ok(near.basis.includes('25 cm'));
  assert.ok(near.basis.includes('校正'));
  assert.equal(near.sources.length,1);
});

test('缺测、年龄、不可识别记录不生成误导性正常标签', () => {
  assert.equal(rules.vision('',true,12).label,'未提供');
  assert.equal(rules.vision('-300',true,12).label,'待核对记录');
  assert.equal(rules.vision('J1',true,12).label,'待核对记录');
  assert.equal(rules.vision('0.75',true,12).label,'待核对视力表');
  assert.equal(rules.vision('1',true,5).label,'需按年龄评价');
});

test('视力标签能打开各眼对应依据，原有总分弹窗兼容', () => {
  let config;
  vm.runInNewContext(fs.readFileSync(require.resolve('../profile.js'),'utf8'), {
    Vue:{ createApp(app) { config=app; return {mount(){}}; } },
    AiPanelMixin:{}, QaPanel:{}, ProfileRules:rules,
  });
  const rows = config.computed.observationRows.call({
    basic:{age:12,left_vision:'4.6',right_vision:'5.0',left_near_vision:'1.0',right_near_vision:'0.8'},
    record:null,
  });
  for (const row of rows.filter(row => row.evaluation)) {
    const state = {observationRows:rows,factMap:{},refPop:null};
    config.methods.openRef.call(state,row.ref);
    assert.equal(state.refPop,row.ref);
    const card = config.computed.refCard.call(state);
    assert.ok(card.title.includes(row.label));
    assert.equal(card.text,row.evaluation.basis);
    assert.ok(card.sources[0].url.startsWith('https://'));
  }
  assert.equal(config.computed.refCard.call({refPop:'TOTAL',overall:{score_basis:'total basis'},profile:{}}).text,'total basis');
});

test('小学初中均显示参考测算，高中识别及缺分规则', () => {
  for (const g of ['小学三年级','一年级','6年级']) assert.equal(rules.schoolStage(g),'primary');
  for (const g of ['初一','初中二年级','八年级','9年级']) assert.equal(rules.schoolStage(g),'junior');
  for (const g of ['高一','高中二年级','十二年级','10年级']) assert.equal(rules.schoolStage(g),'senior');
  assert.equal(rules.estimate(null),null);
  assert.equal(rules.estimate(0),5.5);
  assert.equal(rules.estimate(78.5),8.5);
  assert.equal(rules.estimate(81.1),10);
});
