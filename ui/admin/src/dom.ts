export function el<K extends keyof HTMLElementTagNameMap>(tag: K, className = '', text?: string): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}
export function card(title: string, description = ''): HTMLElement {
  const node = el('section', 'card');
  node.append(el('h2', '', title));
  if (description) node.append(el('p', 'muted card-description', description));
  return node;
}
export function row(...children: Node[]): HTMLDivElement {
  const node = el('div', 'row'); node.append(...children); return node;
}
export function grid(...children: Node[]): HTMLDivElement {
  const node = el('div', 'grid'); node.append(...children); return node;
}
export function note(text: string): HTMLParagraphElement { return el('p', 'note', text); }
export function output(label = '操作结果'): HTMLPreElement {
  const node = el('pre', 'result'); node.setAttribute('aria-label', label); node.textContent = '尚未执行操作。'; return node;
}
export function showResult(node: HTMLElement, value: unknown): void {
  node.textContent = typeof value === 'string' ? value : JSON.stringify(value, null, 2);
}
let fieldSequence = 0;
export function field(labelText: string, input: HTMLElement, help = ''): HTMLLabelElement {
  input.setAttribute('aria-label', labelText);
  const node = el('label', 'field'); node.append(el('span', 'field-label', labelText), input);
  if (help) {
    const description = el('span', 'field-help', help); description.id = `field-help-${++fieldSequence}`;
    input.setAttribute('aria-describedby', description.id); node.append(description);
  }
  return node;
}
export function input(label: string, value = '', type = 'text', help = ''): {wrapper: HTMLLabelElement; input: HTMLInputElement} {
  const node = el('input'); node.type = type; node.value = value;
  if (type === 'password') node.autocomplete = 'new-password';
  return {wrapper: field(label, node, help), input: node};
}
export function select(label: string, values: Record<string, string>, value = ''): {wrapper: HTMLLabelElement; input: HTMLSelectElement} {
  const node = el('select');
  for (const [key, text] of Object.entries(values)) {const option = el('option', '', text); option.value = key; node.append(option);}
  node.value = value;
  return {wrapper: field(label, node), input: node};
}
export function button(text: string, action: () => Promise<void> | void, kind = 'secondary'): HTMLButtonElement {
  const node = el('button', `button ${kind}`, text); node.type = 'button';
  node.addEventListener('click', async () => {
    if (node.disabled || node.dataset.busy === '1') return;
    node.dataset.busy = '1';
    node.disabled = true;
    try { await action(); } finally {delete node.dataset.busy; if (node.isConnected) node.disabled = node.dataset.disabled === '1';}
  });
  return node;
}
export function setDisabled(node: HTMLButtonElement, disabled: boolean): void {
  node.dataset.disabled = disabled ? '1' : '0'; node.disabled = disabled || node.dataset.busy === '1';
}
export function link(text: string, href: string): HTMLAnchorElement {
  const node = el('a', 'button secondary', text); node.href = href; node.target = '_blank'; node.rel = 'noopener noreferrer'; return node;
}
