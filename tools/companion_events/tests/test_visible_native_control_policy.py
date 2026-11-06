"""Compile the real control selection/proof policy without Wine or live output."""
from pathlib import Path
import subprocess


SOURCE = Path(__file__).parents[1]/'visible_native.c'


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


def test_real_public_scan_keeps_boundaries_and_replays_typed_public_events(tmp_path):
    source = SOURCE.read_text()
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
    start = source.index('static void finish_viewer_uid(')
    finish = source[start:source.index('/* Revalidate the node itself',start+1)]
    harness = harness.replace('/*@FINISH_UID@*/',finish)
    harness = harness.replace('/*@CHILD_POLICY@*/',source[source.index('struct ChildWindow {'):source.index('#ifndef VISIBLE_NATIVE_POLICY_TEST')])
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
