"""Coleta paginada de usuários com evidências de toda a área rolável."""
import json
import re
import time


def next_page(page, number):
    selectors = [
        'a[rel="next"]', 'button[aria-label*="next" i]',
        'a[aria-label*="next" i]', 'button[title*="next" i]',
        'a[title*="next" i]', '.paging-btn-next',
        'button[aria-label*="próxima" i]', 'a[aria-label*="próxima" i]',
    ]
    candidates = [page.locator(selector) for selector in selectors]
    candidates += [page.get_by_role(role, name=re.compile(r'^(next(?: page)?|próxima(?: página)?|seguinte|›|»|>)$', re.I))
                   for role in ('button', 'link')]
    candidates += [page.get_by_role(role, name=str(number + 1), exact=True) for role in ('button', 'link')]
    for locator in candidates:
        for i in range(locator.count()):
            item = locator.nth(i)
            if not item.is_visible():
                continue
            disabled = item.evaluate("e => e.matches(':disabled,[aria-disabled=true],.disabled') || !!e.closest('[aria-disabled=true],.disabled')")
            if not disabled:
                return item
    return None


def scroll_table(table, index):
    return table.evaluate("""(e,index) => {
        const nodes=[];
        for(let p=e.parentElement;p;p=p.parentElement)
            if(p.scrollHeight>p.clientHeight+2 && p.clientHeight>0 &&
               ['auto','scroll'].includes(getComputedStyle(p).overflowY))nodes.push(p);
        if(document.scrollingElement&&!nodes.includes(document.scrollingElement))nodes.push(document.scrollingElement);
        const target=nodes[index];if(!target)return {exists:false,moved:false};
        const viewport=target===document.scrollingElement?{top:0,bottom:innerHeight}:target.getBoundingClientRect();
        let top=Math.max(0,viewport.top);
        const bottom=Math.min(innerHeight,viewport.bottom),rect=e.getBoundingClientRect();
        const x=Math.max(1,Math.min(innerWidth-1,rect.left+rect.width/2));
        for(let i=0;i<4;i++){
            const bottoms=document.elementsFromPoint(x,top+1)
                .filter(n=>!e.contains(n)&&!n.contains(e)&&['fixed','sticky'].includes(getComputedStyle(n).position))
                .map(n=>n.getBoundingClientRect().bottom);
            const next=Math.max(top,...bottoms);if(next<=top+1)break;top=next;
        }
        if(rect.bottom<=bottom+1)return {exists:true,moved:false};
        const height=Math.max(1,bottom-top);
        const overlap=Math.min(height/2,Math.max(48,...[...e.querySelectorAll('tr,[role=row]')].map(r=>r.getBoundingClientRect().height))+
            (e.querySelector('thead')?.getBoundingClientRect().height || 0));
        const before=target.scrollTop;
        target.scrollTop=Math.min(target.scrollHeight-target.clientHeight,before+Math.max(1,height-overlap));
        return {exists:true,moved:target.scrollTop>before+1};
    }""", index)


def collect_users(page, get_table, extract, capture, output, prefix, *, align_header=False):
    records, evidence, fingerprints = {}, [], set()
    number = 1
    while True:
        table = get_table()
        rows = extract(table)
        if not rows:
            raise RuntimeError('A lista de usuários está vazia ou não pôde ser lida.')
        signature = json.dumps(rows, sort_keys=True, ensure_ascii=False)
        if signature in fingerprints:
            raise RuntimeError('Paginação repetiu uma página; coleta interrompida para evitar omissão.')
        fingerprints.add(signature)
        # Percorre ancestrais roláveis internos e a página, sem saltar diretamente ao fim.
        table.evaluate("""e => { for(let p=e.parentElement;p;p=p.parentElement) p.scrollTop=0;
            window.scrollTo(0,0); }""")
        if align_header:
            table.evaluate("""e => {
                const header=e.querySelector('thead,[role=rowgroup]') || e;
                const nodes=[];
                for(let p=e.parentElement;p;p=p.parentElement)
                    if(p.scrollHeight>p.clientHeight+2 && p.clientHeight>0 &&
                       ['auto','scroll'].includes(getComputedStyle(p).overflowY))nodes.push(p);
                if(document.scrollingElement&&!nodes.includes(document.scrollingElement))nodes.push(document.scrollingElement);
                for(const p of nodes){
                    let top=p===document.scrollingElement?0:p.getBoundingClientRect().top+p.clientTop;
                    const rect=header.getBoundingClientRect(), x=Math.max(1,Math.min(innerWidth-1,rect.left+rect.width/2));
                    // Preserva cabecalhos fixos da aplicacao sem esconder as primeiras linhas.
                    for(let i=0;i<4;i++){
                        const bottoms=document.elementsFromPoint(x,top+1)
                            .filter(n=>!e.contains(n)&&!n.contains(e)&&['fixed','sticky'].includes(getComputedStyle(n).position))
                            .map(n=>n.getBoundingClientRect().bottom);
                        const next=Math.max(top,...bottoms);if(next<=top+1)break;top=next;
                    }
                    p.scrollTop+=Math.max(0,header.getBoundingClientRect().top-top);
                }
            }""")
        time.sleep(.2)
        scroll_index = 0
        while True:
            for row in extract(table):
                identity = next((str(v).strip() for k,v in row.items()
                                 if k.casefold() in ('username','login','usuário','usuário/login')), None)
                if not identity:
                    raise RuntimeError('Lista sem identificador de usuário reconhecido.')
                records[identity] = row
            name = f'{prefix}_{len(evidence)+1}.png'
            capture(page, output / name, full_page=False)
            evidence.append(name)
            moved = scroll_table(table, scroll_index)
            if moved['moved']:
                time.sleep(.2)
                continue
            if moved['exists']:
                scroll_index += 1
                # Não gera um print repetido só por passar de um ancestral a outro.
                while True:
                    moved = scroll_table(table, scroll_index)
                    if moved['moved'] or not moved['exists']:
                        break
                    scroll_index += 1
                if moved['moved']:
                    time.sleep(.2)
                    continue
            break
        button = next_page(page, number)
        if button is None:
            return list(records.values()), evidence
        button.click()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                updated = extract(get_table())
                if updated and json.dumps(updated, sort_keys=True, ensure_ascii=False) != signature:
                    break
            except Exception:
                pass
            time.sleep(.2)
        else:
            raise RuntimeError('A próxima página não atualizou a lista de usuários.')
        number += 1
