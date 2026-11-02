import type {Context} from '../context';
import {card, el, field, grid, note} from '../dom';
import {getPath} from '../state';
import {array} from '../types';

type TermList = 'private_terms' | 'blocked_terms' | 'allowed_terms';

function termList(ctx: Context, label: string, key: TermList, help: string): HTMLElement {
  const input = el('textarea'); input.rows = 6; input.spellcheck = false;
  input.value = array(getPath(ctx.draft.value, ['content_safety', key]))
    .filter((value): value is string => typeof value === 'string').join('\n');
  input.addEventListener('input', () => {
    ctx.draft.change(['content_safety', key], input.value.split(/\r?\n/).map(value => value.trim()).filter(Boolean));
    ctx.changed();
  });
  return field(label, input, help);
}

export function contentSafetyPage(ctx: Context): HTMLElement {
  const root = el('div', 'page-stack');
  const rules = card('共用防护规则', '大鲸鱼与小鲸鱼共用同一套直播内容防护规则。保存后重新运行核心生效。');
  rules.append(note('账号密钥/内部资料硬禁默认启用，不由白名单解除。大鲸鱼、小鲸鱼、DeepSeek 和 AI 身份可以正常谈论。'));
  const lists = card('黑白名单', '一行一个词或短语，空行会忽略；留空表示不添加自定义词条。');
  lists.append(termList(ctx, '私人词（硬禁）', 'private_terms',
    '补充不可公开的私人词或内部资料名称，始终优先于白名单。无需在此填写账号密钥，已有硬禁防护。'),
  grid(termList(ctx, '普通黑名单（软禁）', 'blocked_terms',
    '补充不希望公开的词或短语；白名单可纠正这类词条的误判。'),
  termList(ctx, '白名单（仅软禁例外）', 'allowed_terms',
    '仅解除普通黑名单的误判，不能解除私人词、账号密钥或内部资料的硬禁。')));
  root.append(rules, lists); return root;
}
