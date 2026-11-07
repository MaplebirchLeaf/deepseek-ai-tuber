"""Compile the real control selection/proof policy without Wine or live output."""
from pathlib import Path
import subprocess

import pytest


SOURCE = Path(__file__).parents[1]/'visible_native.c'


def _target_harness(source):
    start=source.index('static int process_image_matches(') if 'static int process_image_matches(' in source else source.index('static int owned(')
    ownership=source[start:source.index('static BOOL CALLBACK find_main(',start)]
    template=Path(__file__).with_name('fixtures')/'visible_target_harness.c'
    harness=template.read_text().replace('/*@OWNERSHIP@*/',ownership)
    if 'static int bind_target(' not in source:
        return harness.replace('/*@BIND@*/','GetWindowThreadProcessId(root,&process_id);assert(target_identity(root));(void)replacement;')
    checks=r'''
    assert(last_rights==(PROCESS_QUERY_LIMITED_INFORMATION|SYNCHRONIZE) && handles==1);
    host_pid=102;assert(!target(2));host_pid=101;
    bad_ancestor=1;assert(!target(2));bad_ancestor=0;
    bad_owner=1;assert(!target(2));bad_owner=0;
    invalid_window=1;assert(!target(2));invalid_window=0;
    original.wait_failed=1;assert(!target(2));original.wait_failed=0;
    original.alive=0;current_process=&replacement;
    assert(!target(2) && !target_identity(root));
    release_target();assert(!target_process && !handles);
    unsigned closed=closes;release_target();assert(closes==closed);
    original.alive=1;current_process=&original;
    assert(bind_target());
    instant=deadline;
    assert(!target(2) && target_identity(root)); /* identity expiry is not Live. */
    assert(finish_target() && !handles);instant=10;
    original.bad_image=1;assert(!bind_target() && !handles);original.bad_image=0;
    assert(bind_target());original.bad_image=1;
    assert(!finish_target() && !handles);original.bad_image=0;
    assert(bind_target());query_failed=1;
    assert(!finish_target() && !handles);query_failed=0;
    kill_on_query=1;assert(!bind_target() && !handles);kill_on_query=0;original.alive=1;
    pid_change_on_query=1;assert(!bind_target() && !handles);pid_change_on_query=0;root_pid=101;
    denied=1;assert(!bind_target() && !handles);denied=0;
    assert(bind_target());assert(!bind_target() && handles==1);
    assert(finish_target() && !handles);
    assert(!target(2));
'''
    return harness.replace('/*@BIND@*/','assert(bind_target());').replace('/*@LEASE_CHECKS@*/',checks)


def test_real_native_target_keeps_a_live_process_lease_and_fresh_terminal_identity(tmp_path):
    path=tmp_path/'target.c';path.write_text(_target_harness(SOURCE.read_text()))
    binary=tmp_path/'target'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)


def test_selected_control_is_the_before_proof_and_final_read_detects_transitions(tmp_path):
    source = SOURCE.read_text()
    start = source.index('static int select_control(')
    selection = source[start:source.index('\nstatic ', start+1)]
    start = source.index('static int same_control(')
    comparison = source[start:source.index('\nstatic ', start+1)]
    start = source.index('static struct ControlState observe_control(')
    observe = source[start:source.index('\n/*', start+1)]
    # Use the production call site, so restoring the redundant synchronous read
    # fails this regression rather than silently testing a separate algorithm.
    before_statement = next(line.strip().split(';', 1)[1] for line in source.splitlines()
                            if 'trace_step("control_before");' in line)
    harness = tmp_path/'control.c'
    harness.write_text('''
#include <stddef.h>
typedef long LONG;
typedef struct { int refs; } IAccessible;
struct ControlState { LONG group_id,button_id; int kind; };
static struct ControlState selected_control, next_control;
static IAccessible *control_ref;
static LONG control_group_id;
static int checks;
static struct ControlState inspect_control(IAccessible *group,LONG id) {
    (void)group;(void)id;checks++;return next_control;
}
static void IAccessible_AddRef(IAccessible *group) {group->refs++;}
''' + observe + selection + comparison + '\nint main(void) {\n' + '''
    (void)selected_control;
    IAccessible group={0};
    next_control=(struct ControlState){-10,-11,2};
    if(!select_control(&group,-10)||checks!=1||group.refs!=1)return 1;
    struct ControlState control_before={0};
''' + before_statement + '\n' + '''
    if(checks!=1||!same_control(control_before,next_control))return 2;
    struct ControlState control_after=observe_control();
    if(checks!=2||!same_control(control_before,control_after))return 3;
    next_control=(struct ControlState){-10,-11,1};
    if(same_control(control_before,observe_control()))return 4;
    next_control=(struct ControlState){-10,-12,2};
    if(same_control(control_before,observe_control()))return 5;
    next_control=(struct ControlState){0};
    if(same_control(control_before,observe_control()))return 6;
    control_ref=NULL;checks=0;
    if(select_control(&group,-10)||checks!=1)return 7;
    if(select_control(&group,0)||checks!=1)return 8;
    return 0;
}
''')
    binary = tmp_path/'control'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_all_nickname_fragments_must_resolve_to_the_same_sender(tmp_path):
    source = SOURCE.read_text()
    start = source.index('static void merge_viewer_uid(')
    merge = source[start:source.index('\nstatic ', start+1)]
    harness = tmp_path/'sender.c'
    harness.write_text('#include <string.h>\n#include <assert.h>\n'
        '#define SecureZeroMemory(p,n) memset(p,0,n)\n'
        'struct Row {char viewer_uid[21];int viewer_uid_invalid;};\n'+merge+'''
int main(void) {
    char a[21]="12345",b[21]="67890",empty[21]="";
    struct Row row={0};
    merge_viewer_uid(&row,a,1);
    assert(!row.viewer_uid_invalid && !strcmp(row.viewer_uid,a));
    merge_viewer_uid(&row,a,1);
    assert(!row.viewer_uid_invalid && !strcmp(row.viewer_uid,a));
    merge_viewer_uid(&row,b,1);
    assert(row.viewer_uid_invalid && !row.viewer_uid[0]);
    merge_viewer_uid(&row,a,1);
    assert(row.viewer_uid_invalid && !row.viewer_uid[0]);
    row=(struct Row){0};
    merge_viewer_uid(&row,empty,0);
    merge_viewer_uid(&row,a,1);
    assert(row.viewer_uid_invalid && !row.viewer_uid[0]);
    row=(struct Row){0};
    merge_viewer_uid(&row,a,1);
    merge_viewer_uid(&row,empty,0);
    assert(row.viewer_uid_invalid && !row.viewer_uid[0]);
    return 0;
}
''')
    binary = tmp_path/'sender'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(harness),'-o',str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def _public_scan_harness(source):
    start = source.index('static int skip_structural_role(')
    skip = source[start:source.index('\nstatic ',start+1)]
    start = source.index('static void merge_viewer_uid(')
    merge = source[start:source.index('\nstatic ',start+1)]
    start = source.index('static int append(')
    append = source[start:source.index('\nstatic ',start+1)]
    start = source.index('static void scan(')
    scan = source[start:source.index('\n/* Chromium',start+1)]
    template = Path(__file__).with_name('fixtures')/'visible_scan_harness.c'
    harness = template.read_text().replace('/*@FLAGS@*/',source[source.index('enum { CHAT='):source.index('static const WCHAR *CLASS_NAMES')])
    harness = harness.replace('/*@ROWS@*/',source[source.index('struct GiftSpan {'):source.index('/* Identity is optional:')])
    harness = harness.replace('/*@SKIP_ROLE@*/',skip).replace('/*@MERGE_UID@*/',merge)
    harness = harness.replace('/*@APPEND@*/',append).replace('/*@SCAN@*/',scan)
    start = source.index('static void finish_nickname_container(')
    nickname = source[start:source.index('\nstatic ',start+1)]
    harness = harness.replace('/*@FINISH_NICKNAME@*/',nickname)
    start = source.index('static int query_viewer_uid(')
    query = source[start:source.index('\nstatic ',start+1)]
    harness = harness.replace('/*@QUERY_UID@*/',query)
    start = source.index('static int observed_entrance(')
    entrance = source[start:source.index('\nstatic int skip_fold_branch(',start+1)]
    start = source.index('static void emit_row(')
    emit = source[start:source.index('\nstatic ',start+1)].replace('static void emit_row(', 'static void emit_real_row(')
    harness = harness.replace('/*@OBSERVED_ENTRANCE@*/',entrance).replace('/*@REAL_EMIT_ROW@*/',emit)
    harness = harness.replace('/*@ROW_IDS@*/',source[source.index('static LONG emitted_ids['):source.index('static void emit_row(')])
    start = source.index('static void finish_viewer_uid(')
    finish = source[start:source.index('/* Revalidate the node itself',start+1)]
    harness = harness.replace('/*@FINISH_UID@*/',finish)
    harness = harness.replace('/*@CHILD_POLICY@*/',source[source.index('struct ChildWindow {'):source.index('#ifndef VISIBLE_NATIVE_POLICY_TEST')])
    return harness


def test_real_public_scan_keeps_boundaries_and_replays_typed_public_events(tmp_path):
    harness = _public_scan_harness(SOURCE.read_text())
    path = tmp_path/'scan.c';path.write_text(harness)
    binary = tmp_path/'scan'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(binary)],check=True)
    replay = subprocess.run([str(binary)],check=True,capture_output=True,text=True)
    # These are actual scan()/emit_row() frames from a synthetic COM tree.
    # Run the production native parser, catalogue and poll/ACK projector too.
    import json
    from tools.companion_events.visible_native import parse_frames, gift_values
    from tools.companion_events.visible_feed import VisibleFeed
    frames = [json.loads(line) for line in replay.stdout.splitlines()]
    assert len(frames)==6
    envelope = [{'identity':{'hwnd':'0x100ac','windows_pid':32}},
        {'panel':'comments','bounds_valid':True,'bounds':[1,2,300,400]},
        {'panel':'gifts','bounds_valid':True,'bounds':[1,402,300,100]},
        {'control_anchor':{'group_id':-339,'button_id':-337}},*frames,
        {'summary':{'start_button':False,'end_button':True,
            'live_state_source':'companion_main_live_control','control_verified':True,
            'control_groups':1,'control_buttons':1,'control_cache_hit':0}}]
    spans = {}
    view = parse_frames('\n'.join(json.dumps(x) for x in envelope).encode(),
        {10:'100'},'a'*64,gift_out=spans)
    prefix = tmp_path/'prefix'
    catalogue = prefix/'drive_c/users/fixture/AppData/Roaming/webcast_mate/WBStore/giftStore.json'
    catalogue.parent.mkdir(parents=True)
    catalogue.write_text(json.dumps({'giftStore':{'giftList':{
        '1':{'id':463,'name':'小心心','diamond_count':1}}}}))
    catalogue.chmod(0o600)
    gift_values(view,{'prefix':str(prefix),'gift_catalog':str(catalogue)},spans)
    feed = VisibleFeed(lambda:None,clock=lambda:100.,background=False)
    feed.accept({**view,'rows':[]});feed.accept(view)
    batch = feed.poll();events = batch['events']
    assert [x['kind'] for x in events]==['comment','entrance','entrance','gift','gift','comment']
    assert events[0]['text']=='点歌 Let Me Go' and events[0]['username']=='Viewer :'
    assert all('viewer_key' not in x for x in events)
    assert events[1]['text']=='来了'
    assert events[2]['text']=='来了' and events[2]['username']=='Viewer'
    assert events[3]['quantity']==1 and events[3]['gift_unit_price']==1
    assert events[4]['quantity']==1 and events[4]['gift_unit_price']==1
    assert events[5]['text'].startswith('公开礼物提示（数量未确认')
    assert 'gift_unit_price' not in events[5]
    assert feed.ack(batch['batch_id'])=={'acknowledged':True}
    assert feed.poll()['events']==[]
    # The recovered system counter is cumulative. Incrementing it must keep
    # the same combo, while repeating a polled/ACKed snapshot stays inert.
    before=events[4]['combo_key']
    changed=json.loads(json.dumps(envelope))
    changed[8]['row']['text']=changed[8]['row']['text'].replace('x1','x2')
    spans={}
    next_view=parse_frames('\n'.join(json.dumps(x) for x in changed).encode(),
        {10:'100'},'a'*64,gift_out=spans)
    gift_values(next_view,{'prefix':str(prefix),'gift_catalog':str(catalogue)},spans)
    feed.accept(next_view);next_batch=feed.poll()
    assert len(next_batch['events'])==1
    assert next_batch['events'][0]['quantity']==2 and next_batch['events'][0]['combo_key']==before
    feed.ack(next_batch['batch_id']);feed.accept(next_view)
    assert feed.poll()['events']==[]


@pytest.mark.parametrize('row_classes', [
    'message-item chat-message',
    'message-item screen-chat-message',
    'message-item screen-chat-message screen-chat-message-new',
])
def test_official_screen_chat_classes_use_complete_public_comment_path(tmp_path, row_classes):
    source = SOURCE.read_text()
    start = source.index('static ClassBits class_bits(')
    parser = source[start:source.index('\nstruct GiftSpan', start)].replace(
        'static ClassBits class_bits(', 'static ClassBits parsed_class_bits(', 1)
    classes = source[source.index('static const WCHAR *CLASS_NAMES'):source.index('static WCHAR image_path')]
    harness = _public_scan_harness(source).replace(
        'static ClassBits class_bits(BSTR attrs) {return known[attrs[0]]->bits;}',
        classes + parser + '\nstatic ClassBits class_bits(BSTR attrs) {return known[attrs[0]]->bits;}')
    harness = harness[:harness.index('int main(void) {')] + '''
int main(void) {
    struct Node panel={1,CHAT,10,0,u"",1,{0}},scroll={2,SCROLL,10,0,u"",1,{0}};
    struct Node row={3,0,10,-30,u"",2,{0}},anchor={4,0,10,0,u"",1,{0}};
    struct Node nick={5,NICK,10,0,u"",1,{0}},name={6,0,ROLE_SYSTEM_STATICTEXT,0,u"Viewer",0,{0}};
    struct Node body={7,CONTENT,ROLE_SYSTEM_STATICTEXT,0,u"screen-chat-message",0,{0}};
    struct Node *all[]={&panel,&scroll,&row,&anchor,&nick,&name,&body};
    for(unsigned i=0;i<sizeof all/sizeof *all;i++)known[all[i]->index]=all[i];
    panel.children[0]=&scroll;scroll.children[0]=&row;
    row.children[0]=&anchor;row.children[1]=&body;anchor.children[0]=&nick;nick.children[0]=&name;
    row.bits=parsed_class_bits(u"class:ROW_CLASSES;");
    assert((row.bits&(MESSAGE|COMMENT))==(MESSAGE|COMMENT));
    /* Identical message text and unrelated attributes cannot grant a class. */
    assert(!(parsed_class_bits(u"name:screen-chat-message;class:message-item;")&COMMENT));
    assert(!(parsed_class_bits(u"class:message-item screen-chat-message-new;")&COMMENT));
    assert(!(parsed_class_bits(u"class:message-item screen-chat-message-fake;")&COMMENT));
    assert(!(parsed_class_bits(u"class:message-item prefixscreen-chat-message;")&COMMENT));
    row.bits=parsed_class_bits(u"name:screen-chat-message;class:message-item;");
    scan(&panel,0,0,NULL,NULL,NULL);assert(emitted==0);
    row.bits=parsed_class_bits(u"class:ROW_CLASSES;");
    /* A valid class without a public ancestor remains unproven. */
    scan(&row,0,0,NULL,NULL,NULL);assert(emitted==0);
    /* A private panel containing the exact public class never exposes names. */
    panel.bits=CHAT|SECRET;
    unsigned before=name_calls;
    scan(&panel,0,0,NULL,NULL,NULL);assert(emitted==0 && name_calls==before && private_skipped==1);
    panel.bits=CHAT;
    scan(&panel,0,0,NULL,NULL,NULL);
    assert(emitted==1 && delivered.complete && delivered.id==-30);
    assert(!strcmp(delivered.kind,"comment"));
    assert(equal(delivered.nickname,u"Viewer") && equal(delivered.text,u"screen-chat-message"));
    assert(!strcmp(delivered.viewer_uid,"12345") && !delivered.viewer_uid_invalid);
    emit_real_row(&delivered);
    return 0;
}
'''.replace('ROW_CLASSES', row_classes)
    path=tmp_path/'screen-chat.c';path.write_text(harness)
    binary=tmp_path/'screen-chat'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(binary)],check=True)
    replay=subprocess.run([str(binary)],check=True,capture_output=True,text=True)
    import json
    from tools.companion_events.visible_native import parse_frames
    from tools.companion_events.visible_feed import VisibleFeed
    row_frame=json.loads(replay.stdout)
    assert row_frame['complete'] is True and row_frame['row']['kind']=='comment'
    envelope=[{'identity':{'hwnd':'0x100ac','windows_pid':32}},
        {'panel':'comments','bounds_valid':True,'bounds':[1,2,300,400]},
        {'control_anchor':{'group_id':-339,'button_id':-337}},row_frame,
        {'summary':{'start_button':False,'end_button':True,
            'live_state_source':'companion_main_live_control','control_verified':True,
            'control_groups':1,'control_buttons':1,'control_cache_hit':0}}]
    raw=lambda: '\n'.join(json.dumps(x) for x in envelope).encode()
    view=parse_frames(raw(),{10:'100'},'a'*64)
    feed=VisibleFeed(lambda:None,clock=lambda:100.,background=False)
    feed.accept({**view,'rows':[]});feed.accept(view)
    assert [x['kind'] for x in feed.poll()['events']]==['comment']
    # A complete ScreenChat row never supplies missing or false Live proof.
    envelope[-1]['summary'].update(start_button=False,end_button=False,control_verified=False,
        control_groups=0,control_buttons=0)
    envelope.pop(2)
    assert parse_frames(raw(),{10:'100'},'a'*64)['live_state']=='unknown'


@pytest.mark.parametrize('scenario,total', [(case,100) for case in [
    'wide_full', 'wide_quota', 'private', 'partial', 'failure',
    'row_partial', 'child_qi', 'deadline', 'node_budget', 'row_full',
    'over_obtained', 'negative_obtained', 'deadline_row', 'outside_public', 'discovery', 'scroll_shift',
]] + [('wide_full',count) for count in (1,7,8,9,17,63,64,65,130)])
def test_public_children_refs_and_fixed_window(tmp_path, scenario, total):
    harness = _public_scan_harness(SOURCE.read_text())
    harness = harness[:harness.index('int main(void) {')] + r'''
int main(int argc,char **argv) {
    assert(argc==3);
    unsigned total=(unsigned)atoi(argv[2]);assert(total>=1 && total<=130);
    static struct Node tree[392];
    for(unsigned i=1;i<392;i++) {
        tree[i].index=i;tree[i].role=10;tree[i].name=u"";
        known[i]=&tree[i];fixture_refs[i]=1;
    }
    struct Node *panel=&tree[1];panel->bits=CHAT;panel->count=total;
    for(unsigned i=0;i<total;i++) {
        struct Node *row=&tree[2+i],*nick=&tree[2+total+i],*body=&tree[2+2*total+i];
        row->bits=MESSAGE|COMMENT;row->unique=-1000-(LONG)i;row->count=2;
        nick->bits=NICK;nick->role=ROLE_SYSTEM_STATICTEXT;nick->name=u"Viewer";
        body->bits=CONTENT;body->role=ROLE_SYSTEM_STATICTEXT;body->name=u"Hello";
        row->children[0]=nick;row->children[1]=body;panel->children[i]=row;
    }
    row_quota=!strcmp(argv[1],"wide_full") ? 128 : 16;
    if(!strcmp(argv[1],"private"))tree[101].bits|=SECRET;
    if(!strcmp(argv[1],"partial")) {fixture_fault_index=1;fixture_fault_mode=1;}
    if(!strcmp(argv[1],"failure")) {fixture_fault_index=1;fixture_fault_mode=2;}
    if(!strcmp(argv[1],"row_partial")) {fixture_fault_index=101;fixture_fault_mode=1;}
    if(!strcmp(argv[1],"over_obtained")) {fixture_fault_index=1;fixture_fault_mode=3;}
    if(!strcmp(argv[1],"negative_obtained")) {fixture_fault_index=1;fixture_fault_mode=4;}
    if(!strcmp(argv[1],"child_qi"))fixture_qi_failure=101;
    if(!strcmp(argv[1],"deadline"))fixture_expire_after=1;
    if(!strcmp(argv[1],"deadline_row"))fixture_expire_after=2;
    if(!strcmp(argv[1],"outside_public"))panel->bits=0;
    if(!strcmp(argv[1],"discovery")) {panel->bits=0;discovering=1;}
    if(!strcmp(argv[1],"node_budget"))phase_nodes=511;
    if(!strcmp(argv[1],"scroll_shift")) {
        fixture_shift_on_second_batch=1;fixture_incoming=&tree[389];
        tree[389].bits=MESSAGE|COMMENT;tree[389].unique=-2000;tree[389].count=2;
        tree[390].bits=NICK;tree[390].role=ROLE_SYSTEM_STATICTEXT;tree[390].name=u"NewViewer";
        tree[391].bits=CONTENT;tree[391].role=ROLE_SYSTEM_STATICTEXT;tree[391].name=u"NewMessage";
        tree[389].children[0]=&tree[390];tree[389].children[1]=&tree[391];
    }
    if(!strcmp(argv[1],"row_full")) {
        static WCHAR labels[64][2];
        panel->count=1;tree[2].count=64;
        for(unsigned i=0;i<64;i++) {
            struct Node *body=&tree[3+i];body->bits=CONTENT;
            labels[i][0]=(WCHAR)('A'+i%26);
            body->role=ROLE_SYSTEM_STATICTEXT;body->name=labels[i];body->count=0;
            tree[2].children[i]=body;
        }
    }
    scan(panel,0,0,NULL,NULL,NULL);
    assert(fixture_acquired==fixture_released);
    for(unsigned i=1;i<392;i++)assert(fixture_refs[i]==1);
    printf("{\"metrics\":{\"acquired\":%u,\"released\":%u,\"dispatches\":%u,"
        "\"fetch_calls\":%u,\"root_fetches\":%u,\"row_fetches\":%u,\"names\":%u,"
        "\"private_skipped\":%u,\"incomplete\":%u,\"valid\":%d,\"row_ids\":[",
        fixture_acquired,fixture_released,fixture_dispatches,fixture_fetch_calls,
        fixture_root_fetches,fixture_row_fetches,name_calls,private_skipped,incomplete_rows,fixture_valid);
    for(unsigned i=0;i<emitted;i++)printf("%s%d",i?",":"",fixture_row_ids[i]);
    printf("],\"starts\":[");
    for(unsigned i=0;i<fixture_root_fetches;i++)printf("%s%d",i?",":"",fixture_root_starts[i]);
    printf("],\"counts\":[");
    for(unsigned i=0;i<fixture_root_fetches;i++)printf("%s%d",i?",":"",fixture_root_counts[i]);
    puts("]}}");
    return 0;
}
'''
    path=tmp_path/'refs.c';path.write_text(harness)
    binary=tmp_path/'refs'
    flags=['-DVISIBLE_NATIVE_REFCOUNT_TEST']
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',*flags,str(path),'-o',str(binary)],check=True)
    replay=subprocess.run([str(binary),scenario,str(total)],check=True,capture_output=True,text=True)
    import json
    frames=[json.loads(line) for line in replay.stdout.splitlines()]
    metrics=frames[-1]['metrics']
    assert metrics['acquired']==metrics['released']>0
    assert len(metrics['row_ids'])==len(set(metrics['row_ids'])), 'scrolling must not duplicate an IA2 row and reject the complete snapshot'
    if scenario=='wide_full':
        expected=list(range(-999-total,-999-total+min(total,64)))
    elif scenario in ('private','child_qi'):
        expected=list(range(-1098,-1082))
    elif scenario=='row_partial':
        expected=list(range(-1098,-1083))
    elif scenario in ('partial','failure','deadline','node_budget','over_obtained','negative_obtained','deadline_row','outside_public','discovery'):
        expected=[]
    elif scenario=='row_full':
        expected=[-1000]
    else:
        expected=list(range(-1099,-1083))
    assert metrics['row_ids']==expected
    assert metrics['names']==(64 if scenario=='row_full' else 2*len(expected))
    assert metrics['private_skipped']==(scenario=='private')
    assert metrics['incomplete']==(scenario in ('row_partial','deadline_row'))
    assert metrics['valid']==(scenario not in ('deadline','deadline_row'))
    if scenario=='row_full':
        assert metrics['counts']==[1] and metrics['row_fetches']==1
        assert metrics['dispatches']==65 and frames[0]['row']['text']==' '.join(chr(65+i%26) for i in range(64))
    elif scenario in ('outside_public','discovery'):
        assert metrics['counts']==[min(total,64)] and metrics['starts']==[max(0,total-64)]
    else:
        # Cross-process AccessibleChildren creates a proxy for every returned
        # item, even if scan() reaches its row quota before touching it. A
        # busy 100-row public lane must not marshal 64 proxies for 16 rows.
        assert all(1<=count<=8 for count in metrics['counts'])
        if metrics['counts']:
            assert metrics['starts'][0]+metrics['counts'][0]==total
            assert all(metrics['starts'][i]+metrics['counts'][i]==metrics['starts'][i-1]
                       for i in range(1,len(metrics['counts'])))
        if scenario=='wide_quota':
            assert metrics['counts']==[8,8] and metrics['starts']==[92,84]
            assert metrics['dispatches']==48  # 16 row proxies + 32 ordered fragments.
        elif scenario=='scroll_shift':
            assert metrics['counts']==[8,8,8] and metrics['starts']==[92,84,76]
            # All returned rows remain a valid native snapshot, not just a
            # list whose duplicates are hidden by a downstream display.
            from tools.companion_events.visible_native import parse_frames
            envelope=[{'identity':{'hwnd':'0x100ac','windows_pid':32}},
                {'panel':'comments','bounds_valid':True,'bounds':[1,2,300,400]},
                {'control_anchor':{'group_id':-339,'button_id':-337}},*frames[:-1],
                {'summary':{'start_button':False,'end_button':True,
                    'live_state_source':'companion_main_live_control','control_verified':True,
                    'control_groups':1,'control_buttons':1,'control_cache_hit':0}}]
            view=parse_frames('\n'.join(json.dumps(x) for x in envelope).encode(),{10:'100'},'a'*64)
            assert len(view['rows'])==16 and view['live_state']=='live'
        elif scenario=='wide_full':
            assert sum(metrics['counts'])==min(total,64)
        elif scenario=='node_budget':
            assert metrics['counts']==[]
