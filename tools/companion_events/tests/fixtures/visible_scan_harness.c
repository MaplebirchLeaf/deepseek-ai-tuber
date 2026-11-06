/* Local COM fixture for the real scan() body; no Wine or platform I/O. */
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>
#include <assert.h>
#include <stdio.h>
typedef uint16_t WCHAR;
typedef WCHAR *BSTR;
typedef int32_t LONG;
typedef int HRESULT;
typedef void *HWND;
typedef struct Node IAccessible;
typedef IAccessible IServiceProvider;
typedef IAccessible IAccessible2;
struct Node { unsigned index; uint64_t bits; int role; LONG unique;
    const WCHAR *name; unsigned count; IAccessible *children[4]; };
typedef struct {int vt;LONG value;IAccessible *dispatch;} VARIANT;
#define VT_I4 3
#define VT_DISPATCH 9
#define V_VT(v) ((v)->vt)
#define V_I4(v) ((v)->value)
#define V_DISPATCH(v) ((v)->dispatch)
#define CHILDID_SELF 0
#define STATE_SYSTEM_INVISIBLE 32768
#define STATE_SYSTEM_OFFSCREEN 65536
#define ROLE_SYSTEM_STATICTEXT 41
#define SUCCEEDED(hr) ((hr)>=0)
#define FAILED(hr) ((hr)<0)
#define SecureZeroMemory(p,n) memset(p,0,n)
/*@FLAGS@*/
/*@ROWS@*/
/*@SKIP_ROLE@*/
/*@MERGE_UID@*/
static IAccessible *known[16],*panel_refs[2],*control_ref;
static LONG panel_ids[2];
static HWND root=(HWND)1;
static unsigned phase_nodes,nodes,discovery_nodes,public_nodes,ia2_count,attributes_count;
static unsigned private_skipped,names_read,rows_started,row_quota=32,tail_windows;
static unsigned role_calls,name_calls,childcount_calls,emitted,viewer_calls,anchor_addrefs,accessible_releases;
static unsigned rows_emitted,incomplete_rows;
static unsigned uid_outcomes[7],uid_recheck_failed,visible_uid_last_failure;
static int viewer_flip_uid,anchor_path_valid=1;
static int viewer_proxy_registered=1;
static int discovering,state_only,comments_empty,gifts_empty,ACC,SERVICE,IA2;
static struct Row delivered;
static unsigned SysStringLen(BSTR text) {unsigned n=0;while(text&&text[n])n++;return n;}
static void SysFreeString(BSTR text) {free(text);}
static int equal(const WCHAR *a,const WCHAR *b) {unsigned i=0;while(a[i]&&a[i]==b[i])i++;return a[i]==b[i];}
static BSTR clone(const WCHAR *text) {
    unsigned n=SysStringLen((BSTR)text);BSTR out=malloc((n+1)*sizeof(WCHAR));
    assert(out);memcpy(out,text,(n+1)*sizeof(WCHAR));return out;
}
static ClassBits class_bits(BSTR attrs) {return known[attrs[0]]->bits;}
static int target(HWND window) {return window==root;}
static void trace_step(const char *step) {(void)step;}
static void progress(const char *phase) {(void)phase;}
static void cut(struct Row *row) {if(row)row->complete=0;}
static int skip_fold_branch(ClassBits bits,ClassBits inherited) {(void)bits;(void)inherited;return 0;}
static int panel_bounds(IAccessible *acc,unsigned index,LONG unique) {(void)acc;(void)index;(void)unique;return 1;}
static int select_control(IAccessible *acc,LONG unique) {(void)acc;(void)unique;return 1;}
static void VariantInit(VARIANT *value) {memset(value,0,sizeof *value);}
static void VariantClear(VARIANT *value) {(void)value;}
static HRESULT IAccessible_QueryInterface(IAccessible *acc,const int *iid,void **out) {(void)iid;*out=acc;return 0;}
static HRESULT IServiceProvider_QueryService(IServiceProvider *acc,const int *sid,const int *iid,void **out) {
    (void)sid;(void)iid;*out=acc;return 0;
}
static HRESULT IDispatch_QueryInterface(IAccessible *acc,const int *iid,void **out) {(void)iid;*out=acc;return 0;}
static HRESULT IAccessible2_get_windowHandle(IAccessible2 *acc,HWND *out) {(void)acc;*out=root;return 0;}
static HRESULT IAccessible2_get_attributes(IAccessible2 *acc,BSTR *out) {
    WCHAR attrs[2]={(WCHAR)acc->index,0};*out=clone(attrs);return 0;
}
static HRESULT IAccessible2_get_uniqueID(IAccessible2 *acc,LONG *out) {*out=acc->unique;return 0;}
static void IAccessible2_Release(IAccessible2 *acc) {(void)acc;}
static void IServiceProvider_Release(IServiceProvider *acc) {(void)acc;}
static void IAccessible_AddRef(IAccessible *acc) {(void)acc;anchor_addrefs++;}
static void IAccessible_Release(IAccessible *acc) {(void)acc;accessible_releases++;}
static HRESULT IAccessible_get_accState(IAccessible *acc,VARIANT self,VARIANT *out) {
    (void)acc;(void)self;out->vt=VT_I4;out->value=0;return 0;
}
static HRESULT IAccessible_get_accRole(IAccessible *acc,VARIANT self,VARIANT *out) {
    (void)self;role_calls++;out->vt=VT_I4;out->value=acc->role;return 0;
}
static HRESULT IAccessible_get_accName(IAccessible *acc,VARIANT self,BSTR *out) {
    (void)self;name_calls++;*out=clone(acc->name);return 0;
}
static HRESULT IAccessible_get_accChildCount(IAccessible *acc,LONG *out) {childcount_calls++;*out=acc->count;return 0;}
static HRESULT AccessibleChildren(IAccessible *acc,LONG start,LONG count,VARIANT *out,LONG *obtained) {
    for(LONG i=0;i<count;i++) {out[i].vt=VT_DISPATCH;out[i].dispatch=acc->children[start+i];}
    *obtained=count;return 0;
}
static int visible_viewer_uid(IAccessible *anchor,char out[21]) {
    (void)anchor;viewer_calls++;memset(out,0,21);memcpy(out,viewer_flip_uid&&viewer_calls%2==0?"67890":"12345",5);return 1;
}
static void json_text(const WCHAR *text) {
    putchar('"');for(unsigned i=0;text[i];i++)printf("\\u%04x",text[i]);putchar('"');
}
/*@OBSERVED_ENTRANCE@*/
/*@REAL_EMIT_ROW@*/
/*@QUERY_UID@*/
static void emit_row(struct Row *row) {assert(row->complete);delivered=*row;emitted++;}
/*@APPEND@*/
/*@FINISH_NICKNAME@*/
/*@CHILD_POLICY@*/
static int cached_public_path(IAccessible *anchor,IAccessible *row) {(void)anchor;(void)row;return anchor_path_valid;}
/*@FINISH_UID@*/
/*@SCAN@*/
int main(void) {
    /* Name, body and private subtree remain exactly as with the old path. */
    struct Node c={1,CHAT,10,0,u"",1,{0}},s={2,SCROLL,10,0,u"",1,{0}};
    struct Node r={3,MESSAGE|COMMENT,10,-30,u"",2,{0}},a={4,0,10,0,u"",1,{0}};
    struct Node n={5,NICK,10,0,u"",1,{0}},nt={6,0,ROLE_SYSTEM_STATICTEXT,0,u"Viewer",0,{0}};
    struct Node body={7,CONTENT,ROLE_SYSTEM_STATICTEXT,0,u"Hello",0,{0}};
    struct Node g={8,GIFT,10,0,u"",1,{0}},gs={9,GIFT_SCROLL,10,0,u"",1,{0}};
    struct Node empty={10,0,ROLE_SYSTEM_STATICTEXT,0,u"展示本场直播的礼物消息",0,{0}};
    struct Node secret={11,SECRET,10,0,u"",1,{0}},secret_text={12,0,ROLE_SYSTEM_STATICTEXT,0,u"PRIVATE",0,{0}};
    struct Node n2={13,NICK,10,0,u"",1,{0}},badge={14,0,ROLE_SYSTEM_STATICTEXT,0,u":",0,{0}};
    struct Node other_anchor={15,0,10,0,u"",1,{0}};
    struct Node *all[]={&c,&s,&r,&a,&n,&nt,&body,&g,&gs,&empty,&secret,&secret_text,&n2,&badge,&other_anchor};
    for(unsigned i=0;i<sizeof all/sizeof *all;i++)known[all[i]->index]=all[i];
    c.children[0]=&s;s.children[0]=&r;r.children[0]=&a;r.children[1]=&body;
    a.count=2;a.children[0]=&n;a.children[1]=&n2;n.children[0]=&nt;n2.children[0]=&badge;
    other_anchor.children[0]=&n2;g.children[0]=&gs;gs.children[0]=&empty;
    secret.children[0]=&secret_text;
    scan(&c,0,0,NULL,NULL,NULL);scan(&g,0,0,NULL,NULL,NULL);scan(&secret,0,0,NULL,NULL,NULL);
    assert(emitted==1 && delivered.id==-30 && delivered.complete);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Hello",6*sizeof(WCHAR)));
    assert(!strcmp(delivered.viewer_uid,"12345")&&!delivered.viewer_uid_invalid);
    assert(role_calls==8); /* Real scan() saves the four structural role RPCs. */
    assert(name_calls==4 && names_read==4 && gifts_empty && !comments_empty);
    /* Both nickname spans share the recursive parent's exact pointer. Only
     * one initial DOM query plus the final fresh query may be performed. */
    assert(delivered.nickname_spans==2 && viewer_calls==2);
    assert(private_skipped==1 && childcount_calls==12 && anchor_addrefs==1 && accessible_releases==11);
    viewer_proxy_registered=0;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==2 && delivered.complete && viewer_calls==2 && accessible_releases==19);
    assert(!delivered.viewer_uid[0] && delivered.viewer_uid_invalid);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Hello",6*sizeof(WCHAR)));
    viewer_proxy_registered=1;viewer_flip_uid=1;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==3 && delivered.complete && viewer_calls==4);
    assert(!delivered.viewer_uid[0] && delivered.viewer_uid_invalid && anchor_addrefs==2 && accessible_releases==28);
    viewer_flip_uid=0;anchor_path_valid=0;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==4 && delivered.complete && viewer_calls==5);
    assert(!delivered.viewer_uid[0] && delivered.viewer_uid_invalid && anchor_addrefs==3 && accessible_releases==37);
    anchor_path_valid=1;a.count=1;r.count=3;
    r.children[0]=&a;r.children[1]=&other_anchor;r.children[2]=&body;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==5 && delivered.complete && viewer_calls==6);
    /* A different immediate parent is not queried and cannot borrow the
     * first anchor's identity, even if its fake UID would have been equal. */
    assert(!delivered.viewer_uid[0] && delivered.viewer_uid_invalid && anchor_addrefs==4 && accessible_releases==47);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Hello",6*sizeof(WCHAR)));
    /* Chromium may flatten the plain nickname span while retaining the
     * inline-flex colon span. Both are still in the same sender anchor.
     * Reading that first text as a body prefixes song commands with a name. */
    a.count=2;a.children[0]=&n;a.children[1]=&n2;
    r.count=2;r.children[0]=&a;r.children[1]=&body;
    n.bits=0;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==6 && delivered.complete);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Hello",6*sizeof(WCHAR)));
    /* Missing optional UID support must not corrupt the public body either. */
    viewer_proxy_registered=0;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==7 && delivered.complete && !delivered.viewer_uid[0]);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Hello",6*sizeof(WCHAR)));
    body.name=u"点歌 Let Me Go";
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==8 && delivered.complete && !delivered.viewer_uid[0]);
    assert(!memcmp(delivered.nickname,u"Viewer :",9*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"点歌 Let Me Go",13*sizeof(WCHAR)));
    emit_real_row(&delivered);
    /* If even the sender anchor collapsed, the whole message row is not a
     * sender container. Keep its complete text, never move a body into a name. */
    r.count=3;r.children[0]=&n;r.children[1]=&n2;r.children[2]=&body;
    scan(&c,0,0,NULL,NULL,NULL);
    assert(emitted==9 && delivered.complete);
    assert(!memcmp(delivered.nickname,u":",2*sizeof(WCHAR)));
    assert(!memcmp(delivered.text,u"Viewer 点歌 Let Me Go",20*sizeof(WCHAR)));
    /* Fully typed entrance/gift structures use the production serializer.
     * Flattened text alone must not manufacture either kind or quantity. */
    a.count=1;a.children[0]=&n;n.bits=NICK;
    body.bits=0;body.name=u"来了";r.bits=MESSAGE|DISPLAY_TEXT;r.unique=-31;
    r.count=2;r.children[0]=&a;r.children[1]=&body;
    s.children[0]=&g;g.bits=FOLD_WRAPPER;g.children[0]=&gs;
    gs.bits=FOLD_VISIBLE;gs.children[0]=&empty;
    empty.bits=FOLD_ITEM|FOLD_APPEAR;empty.role=10;empty.count=1;empty.children[0]=&r;
    scan(&c,0,0,NULL,NULL,NULL);emit_real_row(&delivered);
    n.bits=0;r.unique=-32;
    scan(&c,0,0,NULL,NULL,NULL);emit_real_row(&delivered);
    c.bits=GIFT;s.bits=GIFT_SCROLL;s.children[0]=&r;
    r.bits=MESSAGE|GIFT_ROW;r.unique=-33;r.count=4;r.children[1]=&body;r.children[2]=&g;r.children[3]=&empty;
    body.name=u"送出";
    n.bits=NICK;g.bits=GIFT_NAME;g.role=ROLE_SYSTEM_STATICTEXT;g.name=u"小心心";g.count=0;
    empty.bits=GIFT_COUNT;empty.role=ROLE_SYSTEM_STATICTEXT;empty.name=u"x1";empty.count=0;
    scan(&c,0,0,NULL,NULL,NULL);emit_real_row(&delivered);
    empty.bits=0;r.unique=-34;
    scan(&c,0,0,NULL,NULL,NULL);emit_real_row(&delivered);
    body.name=u"观众说";r.unique=-35;
    scan(&c,0,0,NULL,NULL,NULL);emit_real_row(&delivered);
    return 0;
}
