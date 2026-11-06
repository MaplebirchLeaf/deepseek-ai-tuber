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


def test_real_public_scan_skips_only_dead_structural_role_reads(tmp_path):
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
    start = source.index('static void finish_viewer_uid(')
    finish = source[start:source.index('/* Revalidate the node itself',start+1)]
    harness = harness.replace('/*@FINISH_UID@*/',finish)
    harness = harness.replace('/*@CHILD_POLICY@*/',source[source.index('struct ChildWindow {'):source.index('#ifndef VISIBLE_NATIVE_POLICY_TEST')])
    path = tmp_path/'scan.c';path.write_text(harness)
    binary = tmp_path/'scan'
    subprocess.run(['/usr/bin/cc','-std=c11','-Wall','-Wextra','-Werror',str(path),'-o',str(binary)],check=True)
    subprocess.run([str(binary)],check=True)
