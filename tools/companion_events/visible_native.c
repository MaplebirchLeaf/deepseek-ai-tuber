/* SPDX-License-Identifier: GPL-3.0-only
 * One bounded IA2 snapshot of the exact Companion's public visible panels.
 * No input, screenshots, arbitrary Name dump, Value/TextPattern or networking.
 * image_path is supplied only by the owner/hash-checked Python adapter.
 */
/* Public lists are chronological; visit their tail, but preserve the order of
 * text fragments within a row. This pure policy is also tested without Wine. */
struct ChildWindow { long start, count; int reverse; };
static struct ChildWindow child_window(long total, int in_row) {
    long count=total>64 ? 64 : total;
    return (struct ChildWindow){in_row ? 0 : total-count, count, !in_row};
}
static long child_index(struct ChildWindow window, long index) {
    return window.reverse ? window.count-1-index : index;
}
static inline struct ChildWindow child_batch(struct ChildWindow window, long consumed) {
    long count=window.count-consumed;
    if(count>8)count=8;
    return (struct ChildWindow){window.start+(window.reverse ? window.count-consumed-count : consumed),count,window.reverse};
}

#ifndef VISIBLE_NATIVE_POLICY_TEST
#define COBJMACROS
#include <windows.h>
#include <ole2.h>
#include <oleacc.h>
#include <servprov.h>
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "iaccessible2.h"

static const IID ACC = {0x618736e0, 0x3c3d, 0x11cf, {0x81,0x0c,0,0xaa,0,0x38,0x9b,0x71}};
static const IID SERVICE = {0x6d5140c1, 0x7436, 0x11ce, {0x80,0x34,0,0xaa,0,0x60,9,0xfa}};
static const IID IA2 = {0xe89f726e, 0xc4f4, 0x4c19, {0xbb,0x19,0xb6,0x47,0xd7,0xfa,0x84,0x78}};
#include "visible_viewer_uid.h"
enum { CHAT=1u, SCROLL=2u, SECRET=0x3cu|(0xfu<<19), TEST=1u<<6, MESSAGE=1u<<7,
       COMMENT=1u<<8, GIFT=1u<<9, GIFT_SCROLL=1u<<10, GIFT_ROW=1u<<11, CONTENT=1u<<14, NICK=1u<<15,
       GIFT_NAME=1u<<16, GIFT_COUNT=1u<<17, DISPLAY_TEXT=1u<<18,
       BUTTON_GROUP=1u<<23, LIVE_BTN=1u<<24, START_BTN=1u<<25, OVER_BTN=1u<<26,
       DISABLED_BTN=1u<<27, WAITING_BTN=1u<<28 };
typedef uint64_t ClassBits;
#define FOLD_WRAPPER (UINT64_C(1)<<29)
#define FOLD_VISIBLE (UINT64_C(1)<<30)
#define FOLD_ITEM (UINT64_C(1)<<31)
#define FOLD_APPEAR (UINT64_C(1)<<32)
#define FOLD_DISAPPEAR (UINT64_C(1)<<33)
#define CLASS_INVALID (UINT64_C(1)<<63)
static const WCHAR *CLASS_NAMES[] = {
    u"chat-area", u"chat-scroll-box", u"secret-chat", u"secret-chat-list",
    u"secret-chat-modal", u"show-secret", u"test-chat-item", u"message-item",
    u"chat-message", u"gift-area", u"gift-scroll-box", u"new-gift-item",
    u"notice-message", u"social-message", u"chat-content", u"nick-name", u"gift-name", u"gift-count",
    u"diplay-text", u"room_channel_secret_access_message", u"secret-chat-value", u"secret-chat-tip", u"secret-chat-label",
    u"room-live-btngroup", u"live-btn", u"start-live-btn", u"over-live-btn", u"disabled", u"waiting",
    u"fold-area", u"chat-fold-area", u"chat-fold-area-item", u"appear", u"disapear"
};
static WCHAR image_path[2048];
static HWND root, renderer;
static DWORD process_id;
static HANDLE target_process;
static double deadline;
static unsigned main_count, renderer_count, nodes, ia2_count, attributes_count;
static unsigned panels, private_skipped, names_read, rows_emitted, truncated;
/* truncated counts omitted ranges/failed lookups, not partial delivered rows.
 * Discovery cuts are independent of complete public rows; incomplete_rows are
 * dropped before serialization. Tail windows intentionally omit older rows. */
static unsigned phase_nodes, discovery_nodes, public_nodes, incomplete_rows, tail_windows, rows_started, row_quota;
static unsigned discovery_cuts, public_cuts;
static int discovering=1, state_only, viewer_proxy_registered;
static IAccessible *panel_refs[2];
static LONG panel_ids[2];
static IAccessible *control_ref;
static LONG control_group_id;
static unsigned control_cache_hit, main_fallback_attempted, main_fallback_nodes;
static unsigned control_checks;
static unsigned uid_outcomes[7],uid_recheck_failed;
static ULONGLONG control_ms, cache_ms, discovery_ms, public_ms;
static int comments_empty, gifts_empty;
static const char *read_phase="initial", *read_step="initial";
/* Separate, fixed diagnostics: never mix trace records with public row data.
 * At most 512 short lines (<64 KiB); the last marks an exhausted trace budget. */
static unsigned trace_steps;
static void trace_step(const char *step) {
    read_step=step;
    if(state_only || trace_steps>=512)return;
    const char *reported=trace_steps==511?"trace_limit":step;
    trace_steps++;
    fprintf(stderr,"{\"progress\":{\"phase\":\"%s\",\"step\":\"%s\",\"nodes\":%u,\"public_panels\":%u}}\n",
        read_phase,reported,nodes,panels);
    fflush(stderr);
}
static void progress(const char *phase) {
    read_phase=phase;
    printf("{\"progress\":{\"phase\":\"%s\",\"nodes\":%u,\"public_panels\":%u}}\n",phase,nodes,panels);
    fflush(stdout);
}

static double now(void) {
    struct timespec value;
    if (clock_gettime(CLOCK_REALTIME, &value)) return 1.0e100;
    return value.tv_sec + value.tv_nsec / 1.0e9;
}
static int equal(const WCHAR *a, const WCHAR *b) {
    for (unsigned i=0; i<2048; i++) {
        if (a[i]!=b[i]) return 0;
        if (!a[i]) return 1;
    }
    return 0;
}
static int process_image_matches(HANDLE process) {
    DWORD length=2048;
    WCHAR path[2048];
    return process && QueryFullProcessImageNameW(process,0,path,&length)
        && length<2048 && equal(path,image_path);
}
static int owned(HWND window) {
    DWORD pid=0;
    GetWindowThreadProcessId(window, &pid);
    HANDLE process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, pid);
    if (!process) return 0;
    int valid=process_image_matches(process) && (!process_id || process_id==pid);
    CloseHandle(process);
    return valid;
}
/* Keep one live process-object lease only after unique main-window discovery.
 * A signaled/failed handle or a changed HWND owner rejects every subsequent
 * node. This cannot grant a reused PID the old process object's authority. */
static int bound_target(HWND window) {
    DWORD pid=0;
    return target_process && IsWindow(window)
        && GetWindowThreadProcessId(window,&pid) && pid==process_id
        && WaitForSingleObject(target_process,0)==WAIT_TIMEOUT
        && GetAncestor(window,GA_ROOT)==root && GetAncestor(window,GA_ROOTOWNER)==root;
}
static int target_identity(HWND window) {
    /* The terminal identity proof deliberately has no scan deadline. An
     * expired scan can still report its owned target with unknown Live. */
    return bound_target(window) && process_image_matches(target_process) && bound_target(window);
}
static int target(HWND window) { return now()<deadline && bound_target(window); }
static void release_target(void) {
    HANDLE process=target_process;
    target_process=NULL;
    if(process)CloseHandle(process);
}
static int bind_target(void) {
    if(target_process || !GetWindowThreadProcessId(root,&process_id) || !process_id)return 0;
    target_process=OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION|SYNCHRONIZE,FALSE,process_id);
    if(!target_identity(root)) {release_target();return 0;}
    return 1;
}
static int finish_target(void) {
    int verified=target_identity(root);
    release_target();
    return verified;
}
static BOOL CALLBACK find_main(HWND window, LPARAM unused) {
    (void)unused;
    WCHAR text[128];
    if (now()>=deadline) return FALSE;
    if (!IsWindowVisible(window) || GetWindow(window, GW_OWNER)
        || GetAncestor(window, GA_ROOT)!=window || !owned(window)) return TRUE;
    if (GetWindowTextW(window, text, 128)>0 && equal(text, u"直播伴侣")
        && GetClassNameW(window, text, 128)>0 && equal(text, u"Chrome_WidgetWin_1")) {
        root=window;
        main_count++;
    }
    return main_count<2;
}
static BOOL CALLBACK find_renderer(HWND window, LPARAM unused) {
    (void)unused;
    WCHAR text[128];
    if (target(window) && IsWindowVisible(window) && GetClassNameW(window, text, 128)>0
        && equal(text, u"Chrome_RenderWidgetHostHWND")) {
        renderer=window;
        renderer_count++;
    }
    return renderer_count<2 && now()<deadline;
}

/* Parse IA2's escaped key:value; entries. Keep only fixed class-token matches. */
static ClassBits class_bits(BSTR attributes) {
    WCHAR key[32], value[2048];
    ClassBits result=0;
    unsigned k=0, v=0, length=SysStringLen(attributes);
    int in_value=0, escaped=0, overflow=0;
    if (length>16384) return CLASS_INVALID;
    for (unsigned i=0; i<=length; i++) {
        WCHAR ch=attributes[i];
        if (!escaped && ch=='\\') { escaped=1; continue; }
        if (!escaped && (ch==';' || !ch)) {
            key[k]=0; value[v]=0;
            if (overflow) { SecureZeroMemory(value, sizeof value); return CLASS_INVALID; }
            if (!overflow && equal(key, u"class")) {
                for (unsigned first=0; first<v;) {
                    while (first<v && (value[first]==' ' || value[first]=='\t' || value[first]=='\n')) first++;
                    unsigned end=first;
                    while (end<v && value[end]!=' ' && value[end]!='\t' && value[end]!='\n') end++;
                    WCHAR saved=value[end]; value[end]=0;
                    for (unsigned j=0; j<sizeof CLASS_NAMES/sizeof *CLASS_NAMES; j++) if (equal(value+first, CLASS_NAMES[j])) result|=UINT64_C(1)<<j;
                    /* Both official ScreenChat/PrivilegeScreenChat rows use
                     * this exact public message class; "-new" is only styling. */
                    if (equal(value+first, u"screen-chat-message")) result|=COMMENT;
                    value[end]=saved; first=end;
                }
            }
            k=v=0; in_value=overflow=0;
            continue;
        }
        if (!escaped && ch==':' && !in_value) { in_value=1; continue; }
        if (in_value) { if (v<2047) value[v++]=ch; else overflow=1; }
        else { if (k<31) key[k++]=ch; else overflow=1; }
        escaped=0;
    }
    SecureZeroMemory(value, sizeof value);
    return result;
}
struct GiftSpan { unsigned kind, length; WCHAR text[512]; };
struct Row {
    LONG id;
    const char *kind;
    WCHAR text[4096], nickname[256];
    unsigned text_length, nickname_length, nickname_spans;
    char viewer_uid[21];
    int viewer_uid_invalid;
    IAccessible *viewer_anchor;
    IAccessible *row_owner;
    IAccessible *nickname_container;
    int nickname_container_finished;
    int folded_entry_candidate;
    struct GiftSpan spans[16];
    unsigned span_count;
    int complete;
};
/* Identity is optional: a missing or conflicting sender anchor never drops
 * valid public chat, but must not borrow another span's stable identity. */
static int query_viewer_uid(IAccessible *anchor, char output[21]) {
    int valid=visible_viewer_uid(anchor,output);
    if (visible_uid_last_failure<7)uid_outcomes[visible_uid_last_failure]++;
    return valid;
}
static void merge_viewer_uid(struct Row *row, const char uid[21], int valid) {
    if(row->viewer_uid_invalid || !valid || (row->viewer_uid[0] && strcmp(row->viewer_uid,uid))) {
        row->viewer_uid_invalid=1;
        SecureZeroMemory(row->viewer_uid,sizeof row->viewer_uid);
        return;
    }
    memcpy(row->viewer_uid,uid,sizeof row->viewer_uid);
}
static void cut(struct Row *row) {
    truncated++;
    if (discovering) discovery_cuts++; else public_cuts++;
    if (row) row->complete=0;
}
/* A plain nickname span can disappear from Chromium's AX tree while its
 * inline-flex colon span survives. Recover only text inside that same NICK
 * parent, never split a flattened public message or infer a sender identity.
 * The pointer is used only until that still-active parent traversal returns. */
static void finish_nickname_container(struct Row *row, unsigned body_start, unsigned nickname_start) {
    if (strcmp(row->kind,"comment") || nickname_start || row->nickname_length!=1
            || (row->nickname[0]!=':' && row->nickname[0]!=0xff1a)
            || row->nickname_container==row->row_owner
            || row->text_length<=body_start) return;
    unsigned first=body_start;
    if (first && row->text[first]==' ') first++;
    unsigned length=row->text_length-first;
    if (!length) return;
    if (length+2>=256) { cut(row); return; }
    WCHAR colon=row->nickname[0];
    memcpy(row->nickname,row->text+first,length*sizeof(WCHAR));
    row->nickname[length]=' ';row->nickname[length+1]=colon;row->nickname[length+2]=0;
    row->nickname_length=length+2;
    SecureZeroMemory(row->text+body_start,(row->text_length-body_start)*sizeof(WCHAR));
    row->text_length=body_start;row->text[body_start]=0;
}
static int append(WCHAR *buffer, unsigned *used, unsigned limit, BSTR label) {
    unsigned length=SysStringLen(label), separator=*used && length ? 1 : 0;
    if (length>=limit || *used+separator+length>=limit) return 0;
    for (unsigned i=0;i<length;i++) if (!label[i] || label[i]==127
        || (label[i]<32 && label[i]!='\n' && label[i]!='\r' && label[i]!='\t')) return 0;
    if (separator) buffer[(*used)++]=' ';
    for (unsigned i=0; i<length; i++) buffer[(*used)++]=label[i];
    buffer[*used]=0;
    return 1;
}
static void json_text(const WCHAR *value) {
    char utf8[16384];
    int size=WideCharToMultiByte(CP_UTF8, 0, value, -1, utf8, sizeof utf8, NULL, NULL);
    putchar('"');
    for (int i=0; i<size-1; i++) {
        unsigned char ch=utf8[i];
        if (ch=='"' || ch=='\\') { putchar('\\'); putchar(ch); }
        else if (ch<32) printf("\\u%04x", ch);
        else putchar(ch);
    }
    putchar('"');
    SecureZeroMemory(utf8, sizeof utf8);
}
/* The original 13.2.4 UI puts normal member ACTION_ENTER in its active
 * folded lane. Its dedicated nickname is separate from the fixed "来了"
 * body. Ordinary comments and generic system rows are never promoted. */
static int observed_entrance(int active_fold, unsigned nickname_spans,
                             const WCHAR *nickname, const WCHAR *text) {
    if (!active_fold || nickname_spans!=1 || !nickname[0]) return 0;
    unsigned i=0;
    while (text[i]==' ' || text[i]=='\t' || text[i]=='\r' || text[i]=='\n' || text[i]==0xa0) i++;
    if (text[i]!=0x6765 || text[i+1]!=0x4e86) return 0;
    i+=2;
    while (text[i]==' ' || text[i]=='\t' || text[i]=='\r' || text[i]=='\n' || text[i]==0xa0) i++;
    return !text[i];
}
/* Original 13.2.4's active fold consumer admits Like or ACTION_ENTER only.
 * A Like row has a different fixed suffix. If AX flattened the nickname,
 * recover only this complete system template, never an ordinary chat row. */
static void recover_folded_entrance(struct Row *row) {
    if (!row->folded_entry_candidate || strcmp(row->kind,"notice")
            || row->nickname_spans || row->nickname_length) return;
    unsigned first=0,end=row->text_length;
    while (first<end && (row->text[first]==' ' || row->text[first]==0xa0)) first++;
    while (end>first && (row->text[end-1]==' ' || row->text[end-1]==0xa0)) end--;
    if (end-first<4 || row->text[end-2]!=0x6765 || row->text[end-1]!=0x4e86) return;
    unsigned name_end=end-2;
    if (row->text[name_end-1]!=' ' && row->text[name_end-1]!=0xa0) return;
    while (name_end>first && (row->text[name_end-1]==' ' || row->text[name_end-1]==0xa0)) name_end--;
    unsigned length=name_end-first;
    if (!length || length>80) return;
    memcpy(row->nickname,row->text+first,length*sizeof(WCHAR));
    row->nickname[length]=0;row->nickname_length=length;
    SecureZeroMemory(row->text,row->text_length*sizeof(WCHAR));
    row->text[0]=0x6765;row->text[1]=0x4e86;row->text[2]=0;row->text_length=2;
    row->kind="entrance";
}
static int skip_fold_branch(ClassBits bits, ClassBits inherited) {
    /* fold-area has an opacity:0 sizing copy next to chat-fold-area. No text
     * from that copy, or the departing animated item, belongs to this read. */
    return ((inherited&FOLD_WRAPPER) && !(inherited&FOLD_VISIBLE) && !(bits&FOLD_VISIBLE))
        || ((bits&FOLD_ITEM) && (!(bits&FOLD_APPEAR) || (bits&FOLD_DISAPPEAR)));
}
/* No Role/Name outside a typed row can contribute an event. Public-pane and
 * Live proof use owned class/state/control metadata, never placeholder text.
 * Descendants still run their full class/private/visibility checks. */
static int skip_structural_role(ClassBits bits, int in_row) {
    (void)bits;
    return !in_row;
}
/* Chromium may drop an old row while a later child batch is being fetched,
 * shifting an already read row into that batch. Keep the first complete
 * observation once per snapshot; a new helper reads its next revision fresh.
 * Both public panes together admit at most 32 rows; leave a fixed safety bound. */
static LONG emitted_ids[64];
static unsigned emitted_ids_count;
static int emitted_id(LONG id) {
    for(unsigned i=0;i<emitted_ids_count;i++) if(emitted_ids[i]==id)return 1;
    return 0;
}
static void emit_row(struct Row *row) {
    if (!row->complete) { incomplete_rows++; return; }
    if (!row->text_length) return;
    if(emitted_id(row->id)) return;
    if(emitted_ids_count>=64) { incomplete_rows++; return; }
    emitted_ids[emitted_ids_count++]=row->id;
    if (observed_entrance(row->folded_entry_candidate,row->nickname_spans,row->nickname,row->text))
        row->kind="entrance";
    recover_folded_entrance(row);
    printf("{\"row\":{\"row_id\":\"ia2:%d\",\"kind\":\"%s\",\"nickname\":", row->id, row->kind);
    json_text(row->nickname);
    printf(",\"text\":"); json_text(row->text);
    printf(",\"quantity\":null,\"self\":null,\"value_diamonds\":null");
    if(!row->viewer_uid_invalid && row->nickname_spans && row->viewer_uid[0] && strcmp(row->kind,"notice"))
        printf(",\"viewer_uid\":\"%s\"",row->viewer_uid);
    printf("},\"complete\":true");
    if (!strcmp(row->kind,"gift")) {
        printf(",\"gift_spans\":[");
        for (unsigned i=0;i<row->span_count;i++) {
            printf("%s{\"kind\":\"%s\",\"text\":",i?",":"",row->spans[i].kind==1 ? "name" : "count");
            json_text(row->spans[i].text);putchar('}');
        }
        putchar(']');
    }
    puts("}");
    fflush(stdout);
    rows_emitted++;
}
static int panel_bounds(IAccessible *acc, unsigned index, LONG unique) {
    VARIANT self;
    VariantInit(&self); V_VT(&self)=VT_I4; V_I4(&self)=CHILDID_SELF;
    LONG x=0,y=0,width=0,height=0;
    if (FAILED(IAccessible_accLocation(acc,&x,&y,&width,&height,self)) || width<=0 || height<=0) return 0;
    panels++;
    printf("{\"panel\":\"%s\",\"bounds_valid\":true,\"bounds\":[%d,%d,%d,%d],\"unique_id\":%d}\n",
           index==0 ? "comments" : "gifts",x,y,width,height,unique);
    fflush(stdout);
    return 1;
}
/* Cache lookup must not skip the private-ancestor pruning used by discovery.
 * Compare canonical COM identities, not just negative IDs or a shared HWND. */
static int cached_public_path(IAccessible *candidate, IAccessible *lookup_root) {
    IUnknown *expected=NULL,*seen[16]={0};
    IAccessible *current=candidate;
    unsigned count=0;int safe=0;
    if(FAILED(IAccessible_QueryInterface(lookup_root,&IID_IUnknown,(void**)&expected)) || !expected)return 0;
    IAccessible_AddRef(current);
    for(unsigned depth=0;depth<16;depth++) {
        IUnknown *identity=NULL;
        if(FAILED(IAccessible_QueryInterface(current,&IID_IUnknown,(void**)&identity)) || !identity)break;
        int repeated=0;for(unsigned i=0;i<count;i++)if(seen[i]==identity)repeated=1;
        if(repeated){IUnknown_Release(identity);break;}
        seen[count++]=identity;
        IServiceProvider *service=NULL;IAccessible2 *ia2=NULL;BSTR attributes=NULL;HWND host=NULL;
        HRESULT hr=IAccessible_QueryInterface(current,&SERVICE,(void**)&service);
        if(SUCCEEDED(hr)&&service)hr=IServiceProvider_QueryService(service,&ACC,&IA2,(void**)&ia2);
        int valid=SUCCEEDED(hr)&&ia2&&SUCCEEDED(IAccessible2_get_windowHandle(ia2,&host))&&host&&target(host)
            &&SUCCEEDED(IAccessible2_get_attributes(ia2,&attributes))&&attributes
            &&!(class_bits(attributes)&(CLASS_INVALID|SECRET|TEST));
        if(attributes){SecureZeroMemory(attributes,SysStringLen(attributes)*sizeof(WCHAR));SysFreeString(attributes);}
        if(ia2)IAccessible2_Release(ia2);
        if(service)IServiceProvider_Release(service);
        if(!valid)break;
        if(identity==expected){safe=1;break;}
        if(depth==15)break;
        IDispatch *parent=NULL;IAccessible *next=NULL;
        trace_step("parent");
        hr=IAccessible_get_accParent(current,&parent);
        if(SUCCEEDED(hr)&&parent)hr=IDispatch_QueryInterface(parent,&ACC,(void**)&next);
        if(parent)IDispatch_Release(parent);
        if(FAILED(hr)||!next)break;
        IAccessible_Release(current);current=next;
    }
    IAccessible_Release(current);
    for(unsigned i=0;i<count;i++)IUnknown_Release(seen[i]);
    IUnknown_Release(expected);
    return safe;
}
/* The UI may recycle a row while its body is being read. Recheck the exact
 * retained sender anchor after the complete body, including its current path
 * back to this row, before associating a stable identity with that body. */
static void finish_viewer_uid(struct Row *row, IAccessible *row_acc) {
    if(!row->complete || !row->text_length || row->viewer_uid_invalid || !row->viewer_uid[0] || !row->viewer_anchor)return;
    char uid[21]={0};
    VARIANT self,state;
    VariantInit(&self);V_VT(&self)=VT_I4;V_I4(&self)=CHILDID_SELF;VariantInit(&state);
    int valid=target(root) && cached_public_path(row->viewer_anchor,row_acc)
        && SUCCEEDED(IAccessible_get_accState(row->viewer_anchor,self,&state)) && V_VT(&state)==VT_I4
        && !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN))
        && query_viewer_uid(row->viewer_anchor,uid) && target(root) && !strcmp(row->viewer_uid,uid);
    VariantClear(&state);
    if(!valid){uid_recheck_failed++;merge_viewer_uid(row,uid,0);}
    SecureZeroMemory(uid,sizeof uid);
}
/* Revalidate the node itself and the complete public path before any Name. */
static IAccessible *resolve_panel(IAccessible *acc, LONG id, unsigned index) {
    VARIANT child_id, self, state;
    VariantInit(&child_id); V_VT(&child_id)=VT_I4; V_I4(&child_id)=id;
    VariantInit(&self); V_VT(&self)=VT_I4; V_I4(&self)=CHILDID_SELF;
    VariantInit(&state);
    IDispatch *dispatch=NULL;
    IAccessible *child=NULL;
    IServiceProvider *service=NULL;
    IAccessible2 *ia2=NULL;
    HWND host=NULL;
    BSTR attributes=NULL;
    LONG unique=0;
    int valid=0;
    if (id>=0 || !target(root)) return NULL;
    HRESULT hr=IAccessible_get_accChild(acc,child_id,&dispatch);
    if (SUCCEEDED(hr) && dispatch) hr=IDispatch_QueryInterface(dispatch,&ACC,(void**)&child);
    if (SUCCEEDED(hr) && child) hr=IAccessible_QueryInterface(child,&SERVICE,(void**)&service);
    if (SUCCEEDED(hr) && service) hr=IServiceProvider_QueryService(service,&ACC,&IA2,(void**)&ia2);
    if (SUCCEEDED(hr) && ia2 && SUCCEEDED(IAccessible2_get_windowHandle(ia2,&host)) && host && target(host)
        && SUCCEEDED(IAccessible2_get_uniqueID(ia2,&unique)) && unique==id
        && SUCCEEDED(IAccessible2_get_attributes(ia2,&attributes)) && attributes) {
        ClassBits bits=class_bits(attributes), expected=index==0 ? CHAT : index==1 ? GIFT : BUTTON_GROUP;
        if (!(bits&((CLASS_INVALID)|SECRET|TEST)) && (bits&(CHAT|GIFT|BUTTON_GROUP))==expected
            && SUCCEEDED(IAccessible_get_accState(child,self,&state)) && V_VT(&state)==VT_I4
            && !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN))) valid=1;
    }
    VariantClear(&state);
    if (attributes) { SecureZeroMemory(attributes,SysStringLen(attributes)*sizeof(WCHAR)); SysFreeString(attributes); }
    if (ia2) IAccessible2_Release(ia2);
    if (service) IServiceProvider_Release(service);
    if (dispatch) IDispatch_Release(dispatch);
    if(valid && !cached_public_path(child,acc))valid=0;
    if (!valid && child) { IAccessible_Release(child); child=NULL; }
    return child;
}
/* Read only fixed class/state/ID metadata from the owned main window. No
 * accName, account text, default action, SDK stream objects or extra process. */
static int control_metadata(IAccessible *acc, ClassBits *bits, LONG *id, LONG *state) {
    IServiceProvider *service=NULL; IAccessible2 *ia2=NULL;
    BSTR attributes=NULL; HWND host=NULL; VARIANT self,value;
    VariantInit(&self); V_VT(&self)=VT_I4; V_I4(&self)=CHILDID_SELF; VariantInit(&value);
    int valid=0;
    HRESULT hr=IAccessible_QueryInterface(acc,&SERVICE,(void**)&service);
    if(SUCCEEDED(hr)&&service)hr=IServiceProvider_QueryService(service,&ACC,&IA2,(void**)&ia2);
    if(SUCCEEDED(hr)&&ia2&&SUCCEEDED(IAccessible2_get_windowHandle(ia2,&host))&&host&&target(host)
      &&SUCCEEDED(IAccessible2_get_attributes(ia2,&attributes))&&attributes
      &&SUCCEEDED(IAccessible2_get_uniqueID(ia2,id))&&*id<0) {
        *bits=class_bits(attributes);
        if(!(*bits&((CLASS_INVALID)|SECRET|TEST|CHAT|GIFT))
          &&SUCCEEDED(IAccessible_get_accState(acc,self,&value))&&V_VT(&value)==VT_I4) {
            *state=V_I4(&value); valid=1;
        }
    }
    VariantClear(&value);
    if(attributes){SecureZeroMemory(attributes,SysStringLen(attributes)*sizeof(WCHAR));SysFreeString(attributes);}
    if(ia2)IAccessible2_Release(ia2);
    if(service)IServiceProvider_Release(service);
    return valid;
}
/* Zero is unknown, including transitional/disabled/ambiguous controls. */
static int control_kind(ClassBits bits, LONG state) {
    if(state&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE))return 0;
    ClassBits selected=bits&(LIVE_BTN|START_BTN|OVER_BTN|DISABLED_BTN|WAITING_BTN|BUTTON_GROUP);
    if(selected==(LIVE_BTN|START_BTN))return 1;
    if(selected==(LIVE_BTN|OVER_BTN))return 2;
    return 0;
}
struct ControlState { LONG group_id,button_id; int kind; };
static struct ControlState selected_control;
static struct ControlState read_control(IAccessible *group, LONG group_id) {
    struct ControlState result={0}; ClassBits bits=0; LONG id=0,state=0,total=0,obtained=0;
    if(!group||!control_metadata(group,&bits,&id,&state)||id!=group_id
      ||!(bits&BUTTON_GROUP)||(bits&(LIVE_BTN|START_BTN|OVER_BTN|DISABLED_BTN|WAITING_BTN))
      ||(state&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN|STATE_SYSTEM_UNAVAILABLE))
      ||FAILED(IAccessible_get_accChildCount(group,&total))||total!=1)return result;
    VARIANT child; VariantInit(&child);
    if(SUCCEEDED(AccessibleChildren(group,0,1,&child,&obtained))&&obtained==1
      &&V_VT(&child)==VT_DISPATCH&&V_DISPATCH(&child)) {
        IAccessible *button=NULL;
        if(SUCCEEDED(IDispatch_QueryInterface(V_DISPATCH(&child),&ACC,(void**)&button))&&button) {
            ClassBits button_bits=0; LONG button_id=0,button_state=0;
            if(control_metadata(button,&button_bits,&button_id,&button_state)) {
                int kind=control_kind(button_bits,button_state);
                if(kind)result=(struct ControlState){id,button_id,kind};
            }
            IAccessible_Release(button);
        }
    }
    VariantClear(&child);
    return result;
}
static struct ControlState inspect_control(IAccessible *group,LONG group_id) {
    ULONGLONG started=GetTickCount64();
    struct ControlState result=read_control(group,group_id);
    control_checks++;
    control_ms+=GetTickCount64()-started;
    return result;
}
static struct ControlState observe_control(void) {
    return inspect_control(control_ref,control_group_id);
}
/* A matching class is only a candidate. Hidden/transitional/stale groups must
 * not stop discovery before a usable control in this same owned window. */
static int select_control(IAccessible *candidate, LONG id) {
    if(control_ref || id>=0)return 0;
    struct ControlState observed=inspect_control(candidate,id);
    if(!observed.kind)return 0;
    /* This is already the strict before proof. Keep it across discovery and
     * the public read; re-reading immediately would add another synchronous
     * cross-process control traversal without strengthening the final proof. */
    selected_control=observed;
    control_ref=candidate; control_group_id=id; IAccessible_AddRef(candidate);
    return 1;
}
static int same_control(struct ControlState before,struct ControlState after) {
    return before.kind && before.kind==after.kind && before.group_id==after.group_id
        && before.button_id==after.button_id;
}
static void scan(IAccessible *acc, unsigned depth, ClassBits inherited, struct Row *parent_row, struct GiftSpan *parent_span, IAccessible *parent_acc) {
    if (discovering && control_ref && (state_only || (panel_refs[0] && panel_refs[1]))) return;
    if (phase_nodes>=512 || depth>16 || !target(root)) { cut(parent_row); return; }
    nodes++; phase_nodes++;
    if (discovering) discovery_nodes++; else public_nodes++;
    if (!(phase_nodes%64)) progress(discovering ? "discovery" : "public");
    IServiceProvider *service=NULL;
    IAccessible2 *ia2=NULL;
    HWND host=NULL;
    BSTR attributes=NULL;
    LONG unique=0;
    ClassBits bits=0;
    ClassBits flags=0;
    struct Row own_row={0}, *row=parent_row;
    unsigned body_start=row ? row->text_length : 0;
    unsigned nickname_start=row ? row->nickname_length : 0;
    struct GiftSpan *span=parent_span;
    int attributes_ok=0;
    trace_step("metadata");
    HRESULT hr=IAccessible_QueryInterface(acc, &SERVICE, (void**)&service);
    if (SUCCEEDED(hr) && service) hr=IServiceProvider_QueryService(service, &ACC, &IA2, (void**)&ia2);
    if (SUCCEEDED(hr) && ia2) {
        ia2_count++;
        hr=IAccessible2_get_windowHandle(ia2, &host);
        if (SUCCEEDED(hr) && host && target(host)) {
            hr=IAccessible2_get_attributes(ia2, &attributes);
            if (SUCCEEDED(hr) && attributes) {
                attributes_count++;
                bits=class_bits(attributes);
                attributes_ok=!(bits&(CLASS_INVALID));
                if ((bits&(CHAT|GIFT|BUTTON_GROUP)) || (!discovering && (bits&MESSAGE)))
                    IAccessible2_get_uniqueID(ia2, &unique);
                SecureZeroMemory(attributes, SysStringLen(attributes)*sizeof(WCHAR));
                SysFreeString(attributes);
            }
        } else host=NULL;
    }
    if (ia2) IAccessible2_Release(ia2);
    if (service) IServiceProvider_Release(service);
    if (!host || !attributes_ok || !target(host)) { cut(parent_row); return; }
    if (bits&(SECRET|TEST)) { private_skipped++; if (parent_row) cut(parent_row); return; }
    if (!discovering && skip_fold_branch(bits,inherited)) return;
    flags=inherited|bits;
    if (state_only && (bits&(CHAT|GIFT))) return;
    if (discovering && (bits&BUTTON_GROUP)) {
        select_control(acc,unique);
        return;
    }
    /* Discovery reads no UI text/roles. Only the actual public pane needs its
     * visible state and runtime ID; its contents get the full row checks below. */
    if (discovering && !(bits&(CHAT|GIFT))) goto children;
    VARIANT self, state, role;
    VariantInit(&self); VariantInit(&state); VariantInit(&role);
    V_VT(&self)=VT_I4; V_I4(&self)=CHILDID_SELF;
    trace_step("state");
    hr=IAccessible_get_accState(acc, self, &state);
    int visible=SUCCEEDED(hr) && V_VT(&state)==VT_I4
        && !(V_I4(&state)&(STATE_SYSTEM_INVISIBLE|STATE_SYSTEM_OFFSCREEN));
    VariantClear(&state);
    if (!visible) { if (parent_row) cut(parent_row); return; }
    if (discovering) {
        unsigned index=bits&CHAT ? 0 : 1;
        if (panel_refs[index]) return;
        if (panel_bounds(acc,index,unique)) {
            if (!panel_refs[index]) { panel_refs[index]=acc; panel_ids[index]=unique; IAccessible_AddRef(acc); }
        }
        return;
    }
    if (!row && unique && (bits&MESSAGE)
        && ((flags&CHAT && bits&(COMMENT|DISPLAY_TEXT)) || (flags&GIFT && bits&GIFT_ROW))) {
        if(emitted_id(unique)) return;
        own_row.id=unique;
        own_row.row_owner=acc;
        /* Shared rich display rows do not prove a platform entrance type. A
         * nested display fragment stays in its existing outer comment row. */
        own_row.kind=flags&GIFT ? "gift" : bits&COMMENT ? "comment" : "notice";
        own_row.folded_entry_candidate=!(bits&COMMENT) && (bits&DISPLAY_TEXT)
            && (flags&FOLD_VISIBLE) && (flags&FOLD_APPEAR);
        own_row.complete=1;
        row=&own_row;
        rows_started++;
    }
    if (row && !strcmp(row->kind,"gift") && (bits&(GIFT_NAME|GIFT_COUNT))) {
        if (span || row->span_count>=16 || (bits&(GIFT_NAME|GIFT_COUNT))==(GIFT_NAME|GIFT_COUNT)) {
            cut(row); return;
        }
        span=&row->spans[row->span_count++];
        span->kind=bits&GIFT_NAME ? 1 : 2;
    }
    if (row && (bits&NICK)) {
        row->nickname_spans++;
        if (!row->nickname_container_finished && !row->nickname_container)
            row->nickname_container=parent_acc;
        if(!row->viewer_uid_invalid) {
            /* Name/badge spans can share one sender anchor. Reuse only that
             * exact retained parent from this traversal; another parent is
             * ambiguous. The fresh post-body identity proof still runs. */
            char uid[21]={0};
            int valid=viewer_proxy_registered && parent_acc && target(root);
            if(valid && row->viewer_anchor) {
                valid=parent_acc==row->viewer_anchor;
                if(valid)memcpy(uid,row->viewer_uid,sizeof uid);
            } else if(valid) {
                trace_step("viewer_id");
                valid=query_viewer_uid(parent_acc,uid);
            }
            valid=valid && target(root);
            merge_viewer_uid(row,uid,valid);
            if(valid && !row->viewer_uid_invalid && !row->viewer_anchor) {
                row->viewer_anchor=parent_acc;
                IAccessible_AddRef(parent_acc);
            }
            SecureZeroMemory(uid,sizeof uid);
        }
    }
    if(skip_structural_role(bits,row!=NULL)) goto children;
    trace_step("role");
    hr=IAccessible_get_accRole(acc, self, &role);
    int role_id=SUCCEEDED(hr) && V_VT(&role)==VT_I4 ? V_I4(&role) : -1;
    VariantClear(&role);
    if (role_id<0) cut(row);
    if (flags&(CHAT|GIFT) && role_id==ROLE_SYSTEM_STATICTEXT) {
        BSTR label=NULL;
        names_read++;
        trace_step("name");
        if (SUCCEEDED(IAccessible_get_accName(acc, self, &label)) && label) {
            if (row) {
                if (flags&NICK) { if (!append(row->nickname, &row->nickname_length, 256, label)) cut(row); }
                else if (!append(row->text, &row->text_length, 4096, label)) cut(row);
                if (span && !append(span->text,&span->length,512,label)) cut(row);
            }
            if (equal(label, u"展示本场直播的评论互动消息")) comments_empty=1;
            if (equal(label, u"展示本场直播的礼物消息")) gifts_empty=1;
            SecureZeroMemory(label, SysStringLen(label)*sizeof(WCHAR));
            SysFreeString(label);
        } else if (row) cut(row);
    }
children:
    LONG total=0, obtained=0;
    trace_step("childcount");
    hr=IAccessible_get_accChildCount(acc, &total);
    if (FAILED(hr) || total<0) cut(row);
    else if (total>0) {
        struct ChildWindow window=child_window(total, row!=NULL);
        if (total>window.count) { cut(row); if (!discovering && !row) tail_windows++; }
        for (LONG consumed=0; consumed<window.count;) {
            if (discovering && control_ref && (state_only || (panel_refs[0] && panel_refs[1]))) break;
            if (!target(root) || phase_nodes>=512 || (!discovering && !row && rows_started>=row_quota)) {
                cut(row); break;
            }
            /* AccessibleChildren marshals every returned dispatch, including
             * unvisited tail rows. Fetch public containers in small batches
             * so the row quota/time budget also bounds unused COM proxies.
             * Discovery and ordered fragments within a row retain one fetch. */
            struct ChildWindow batch=!discovering && !row && (flags&(CHAT|GIFT))
                ? child_batch(window,consumed) : window;
            LONG count=(LONG)batch.count;
            VARIANT children[64];
            for (LONG i=0; i<count; i++) VariantInit(&children[i]);
            trace_step("children");
            int complete=SUCCEEDED(AccessibleChildren(acc,batch.start,count,children,&obtained)) && obtained==count;
            if (complete) {
                for (LONG n=0; n<obtained; n++) {
                    if (discovering && control_ref && (state_only || (panel_refs[0] && panel_refs[1]))) break;
                    if (!target(root) || phase_nodes>=512 || (!discovering && !row && rows_started>=row_quota)) {
                        cut(row); break;
                    }
                    LONG i=(LONG)child_index(batch,n);
                    if (V_VT(&children[i])==VT_DISPATCH && V_DISPATCH(&children[i])) {
                        IAccessible *child=NULL;
                        trace_step("child_query");
                        if (SUCCEEDED(IDispatch_QueryInterface(V_DISPATCH(&children[i]), &ACC, (void**)&child)) && child) {
                            scan(child, depth+1, flags, row, span, acc);
                            trace_step("release_child");
                            IAccessible_Release(child);
                        } else cut(row);
                    } else if (row) cut(row);
                }
            } else cut(row);
            trace_step("clear_children");
            for (LONG i=0; i<count; i++) VariantClear(&children[i]);
            if (!complete) break;
            consumed+=count;
        }
    }
    if (row && !row->nickname_container_finished && row->nickname_container==acc) {
        finish_nickname_container(row,body_start,nickname_start);
        row->nickname_container_finished=1;row->nickname_container=NULL;
    }
    if (row==&own_row) {
        finish_viewer_uid(row,acc);
        emit_row(row);
        if(row->viewer_anchor)IAccessible_Release(row->viewer_anchor);
        SecureZeroMemory(&own_row,sizeof own_row);
    }
}
/* Chromium can expose a renderer-local AX subtree without the main UI after
 * a view transition. If its fixed anchors are missing, inspect the same owned
 * main window's OBJID_CLIENT tree. Both passes share the original node/time
 * budget; neither reads text until the original public class checks pass. */
static int discovery_complete(void) {
    return control_ref && (state_only || (panel_refs[0] && panel_refs[1]));
}
static void discover_roots(IAccessible *primary) {
    ULONGLONG started=GetTickCount64();
    progress("discovery");
    if (primary) scan(primary,0,0,NULL,NULL,NULL);
    if (!discovery_complete() && phase_nodes<512 && target(root)) {
        IAccessible *main_acc=NULL;
        main_fallback_attempted=1;
        unsigned before=phase_nodes;
        if (SUCCEEDED(AccessibleObjectFromWindow(root,OBJID_CLIENT,&ACC,(void**)&main_acc)) && main_acc) {
            scan(main_acc,0,0,NULL,NULL,NULL);
            IAccessible_Release(main_acc);
        }
        main_fallback_nodes=phase_nodes-before;
    }
    discovery_ms+=GetTickCount64()-started;
}
int main(int argc, char **argv) {
    int probe=argc>1 && !strcmp(argv[1],"resolve-cache");
    state_only=argc>1 && !strcmp(argv[1],"state");
    if ((argc!=4 && argc!=5) || (!probe && !state_only && strcmp(argv[1], "snapshot")) || (probe && argc!=5)) return 2;
    char *tail=NULL;
    deadline=strtod(argv[2], &tail);
    if (!tail || *tail || !(deadline>now() && deadline<=now()+8)) return 2;
    /* Wine's ANSI main argv may use a Windows ACP. Hex keeps the trusted UTF-8
     * image path lossless without changing a global codepage or registry. */
    char utf8[4096];
    size_t length=strlen(argv[3]);
    if (!length || length%2 || length/2>=sizeof utf8) return 2;
    for (size_t i=0; i<length; i+=2) {
        unsigned a=(unsigned char)argv[3][i], b=(unsigned char)argv[3][i+1];
        a=a>='0'&&a<='9'?a-'0':a>='a'&&a<='f'?a-'a'+10:16;
        b=b>='0'&&b<='9'?b-'0':b>='a'&&b<='f'?b-'a'+10:16;
        if (a>15 || b>15 || !(a*16+b)) return 2;
        utf8[i/2]=(char)(a*16+b);
    }
    utf8[length/2]=0;
    if (strncmp(utf8, "Z:\\", 3) || !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, utf8, -1, image_path, 2048)) return 2;
    EnumWindows(find_main, 0);
    if (main_count!=1) return 2;
    if (!bind_target()) return 2;
    if (!target(root)) {release_target();return 2;}
    EnumChildWindows(root, find_renderer, 0);
    if (renderer_count!=1) {release_target();return 2;}
    if (FAILED(CoInitializeEx(NULL, COINIT_APARTMENTTHREADED))) {release_target();return 2;}
    /* This helper is outside the Companion process. An unregistered optional
     * proxy cannot marshal a sender interface; avoid doomed remote queries
     * for every nickname when it is absent. Registration is not identity proof. */
    CLSID viewer_proxy={0};
    viewer_proxy_registered=SUCCEEDED(CoGetPSClsid(&VISIBLE_DOM_NODE,&viewer_proxy));
    IAccessible *acc=NULL;
    progress("object");
    trace_step("object");
    HRESULT hr=AccessibleObjectFromWindow(renderer, OBJID_CLIENT, &ACC, (void**)&acc);
    if(FAILED(hr) && acc) {IAccessible_Release(acc);acc=NULL;}
    printf("{\"identity\":{\"hwnd\":\"0x%llx\",\"windows_pid\":%u}}\n", (unsigned long long)(uintptr_t)root, process_id);
    unsigned cache_hits=0;
    struct ControlState control_before={0},control_after={0};
    if(state_only) {
        if(SUCCEEDED(hr) && acc) {
            unsigned long long cached_root=0; unsigned cached_pid=0; long id=0; char extra=0;
            if(argc==5 && sscanf(argv[4],"%llx,%u,%ld%c",&cached_root,&cached_pid,&id,&extra)==3
              &&cached_root==(unsigned long long)(uintptr_t)root&&cached_pid==process_id&&id<0&&id>INT32_MIN) {
                IAccessible *cached=resolve_panel(acc,(LONG)id,2);
                if(cached){control_cache_hit=select_control(cached,(LONG)id);IAccessible_Release(cached);}
            }
        }
        if(!control_ref)discover_roots(acc);
        control_before=selected_control;control_after=observe_control();
        int control_verified=same_control(control_before,control_after)&&target(root);
        if(control_verified)printf("{\"control_anchor\":{\"group_id\":%d,\"button_id\":%d}}\n",control_after.group_id,control_after.button_id);
        if(control_ref)IAccessible_Release(control_ref);
        if(acc)IAccessible_Release(acc);
        CoUninitialize();
        int verified=finish_target();
        printf("{\"summary\":{\"state_only\":true,\"scoped_name_reads\":0,\"nodes\":%u,\"main_fallback_attempted\":%u,\"main_fallback_nodes\":%u,"
          "\"start_button\":%s,\"end_button\":%s,\"control_verified\":%s,\"control_groups\":%u,\"control_buttons\":%u,\"control_cache_hit\":%u,"
          "\"live_state_source\":\"companion_main_live_control\",\"verified\":%s}}\n",nodes,main_fallback_attempted,main_fallback_nodes,
          control_verified&&control_after.kind==1?"true":"false",control_verified&&control_after.kind==2?"true":"false",
          control_verified?"true":"false",control_verified?1u:0u,control_verified?1u:0u,control_cache_hit,verified?"true":"false");
        return verified?0:2;
    }
    if (SUCCEEDED(hr) && acc) {
        ULONGLONG started=GetTickCount64();
        progress("cache");
        trace_step("cache_lookup");
        unsigned long long cached_root=0;
        unsigned cached_pid=0;
        long ids[3]={0}; char extra=0;
        if (argc==5 && sscanf(argv[4],"%llx,%u,%ld,%ld,%ld%c",&cached_root,&cached_pid,&ids[0],&ids[1],&ids[2],&extra)==5
            && cached_root==(unsigned long long)(uintptr_t)root && cached_pid==process_id
            && (ids[0]<0 || ids[1]<0) && ids[0]>INT32_MIN && ids[1]>INT32_MIN
            && ids[2]<=0 && ids[2]>INT32_MIN) {
            int valid=1;
            for (unsigned i=0; i<2; i++) if (ids[i]) {
                panel_refs[i]=resolve_panel(acc,(LONG)ids[i],i);
                panel_ids[i]=(LONG)ids[i];
                if (!panel_refs[i]) valid=0;
            }
            if (valid) for (unsigned i=0; i<2; i++) if (panel_refs[i]) cache_hits++;
            if (!valid) for (unsigned i=0; i<2; i++) if (panel_refs[i]) {
                IAccessible_Release(panel_refs[i]); panel_refs[i]=NULL;
            }
            if(ids[2]<0) {
                IAccessible *cached=resolve_panel(acc,(LONG)ids[2],2);
                if(cached){control_cache_hit=select_control(cached,(LONG)ids[2]);IAccessible_Release(cached);}
            }
        }
        if (probe) {
            unsigned simpledom_panels=0, interface_probed=0;
            HRESULT query_hr=E_NOINTERFACE,service_hr=E_NOINTERFACE;
            CLSID proxy={0};
            HRESULT proxy_hr=CoGetPSClsid(&VISIBLE_DOM_NODE,&proxy);
            for (unsigned i=0; i<2; i++) if (panel_refs[i]) {
                /* Probe interface support only on already verified public
                 * containers. Never read node info, attributes or Name here. */
                HRESULT query=E_NOINTERFACE,service=E_NOINTERFACE;
                simpledom_panels+=visible_dom_interface_status(panel_refs[i],&query,&service) ? 1u : 0u;
                if(!interface_probed) {query_hr=query;service_hr=service;interface_probed=1;}
                IAccessible_Release(panel_refs[i]);
            }
            if(control_ref)IAccessible_Release(control_ref);
            IAccessible_Release(acc); CoUninitialize();
            printf("{\"cache_probe\":{\"validated_panels\":%u,\"simpledom_panels\":%u,\"simpledom_query_hr\":%u,\"simpledom_service_hr\":%u,\"simpledom_proxy_hr\":%u,\"scoped_name_reads\":0}}\n",
                cache_hits,simpledom_panels,(unsigned)(uint32_t)query_hr,(unsigned)(uint32_t)service_hr,(unsigned)(uint32_t)proxy_hr);
            int verified=finish_target();
            return verified && cache_hits ? 0 : 2;
        }
        if (cache_hits) {
            for (unsigned i=0; i<2; i++) if (panel_refs[i] && !panel_bounds(panel_refs[i],i,panel_ids[i])) {
                IAccessible_Release(panel_refs[i]); panel_refs[i]=NULL;
            }
        }
        cache_ms+=GetTickCount64()-started;
    }
    if(probe) { /* No primary object: the text-free cache probe must stay inert. */
        if(acc)IAccessible_Release(acc);
        CoUninitialize();
        puts("{\"cache_probe\":{\"validated_panels\":0,\"simpledom_panels\":0,\"scoped_name_reads\":0}}");
        release_target();
        return 2;
    }
    if(!discovery_complete())discover_roots(acc);
    trace_step("control_before");control_before=selected_control;
    if(acc)IAccessible_Release(acc);
    discovering=0;
    if (panels) progress("public");
    row_quota=panel_refs[0] && panel_refs[1] ? 16 : 32;
    ULONGLONG public_started=GetTickCount64();
    for (unsigned i=0; i<2; i++) if (panel_refs[i]) {
        phase_nodes=rows_started=0;
        scan(panel_refs[i],0,0,NULL,NULL,NULL);
        IAccessible_Release(panel_refs[i]);
    }
    public_ms+=GetTickCount64()-public_started;
    trace_step("control_after");control_after=observe_control();
    int control_verified=same_control(control_before,control_after) && target(root);
    /* Selection was strict, but this ID is only a future lookup hint when
     * the final proof failed. It never establishes this snapshot's Live. */
    LONG control_group_hint=control_ref?control_group_id:0;
    trace_step("release_control");
    if(control_ref)IAccessible_Release(control_ref);
    trace_step("uninitialize");
    CoUninitialize();
    trace_step("verify_target");
    int target_verified=finish_target();
    int verified=target_verified && panels;
    if(control_verified)printf("{\"control_anchor\":{\"group_id\":%d,\"button_id\":%d}}\n",control_after.group_id,control_after.button_id);
    int start_button=control_verified && control_after.kind==1;
    int end_button=control_verified && control_after.kind==2;
    trace_step("summary");
    printf("{\"summary\":{\"nodes\":%u,\"ia2_objects\":%u,\"attrs_objects\":%u,\"public_panels\":%u,"
           "\"private_skipped\":%u,\"scoped_name_reads\":%u,\"comments_empty\":%s,\"gifts_empty\":%s,"
           "\"start_button\":%s,\"end_button\":%s,\"control_verified\":%s,\"control_groups\":%u,\"control_buttons\":%u,\"control_cache_hit\":%u,\"control_group_hint\":%d,\"live_state_source\":\"companion_main_live_control\",\"truncated\":%u,"
           "\"discovery_nodes\":%u,\"public_nodes\":%u,\"discovery_cuts\":%u,\"public_cuts\":%u,"
           "\"incomplete_rows\":%u,\"tail_windows\":%u,\"rows_emitted\":%u,\"row_quota_per_panel\":%u,\"cache_hits\":%u,"
           "\"main_fallback_attempted\":%u,\"main_fallback_nodes\":%u,\"control_checks\":%u,\"control_ms\":%llu,\"cache_ms\":%llu,\"discovery_ms\":%llu,\"public_ms\":%llu,"
           "\"viewer_proxy_registered\":%u,\"uid_ok\":%u,\"uid_interface_failed\":%u,\"uid_node_info_failed\":%u,\"uid_not_anchor\":%u,\"uid_attributes_failed\":%u,\"uid_missing\":%u,\"uid_invalid\":%u,\"uid_recheck_failed\":%u,"
           "\"target_verified\":%s,\"verified\":%s,\"phase\":\"%s\",\"last_step\":\"%s\",\"deadline_exhausted\":%s}}\n",
           nodes,ia2_count,attributes_count,panels,private_skipped,names_read,
           comments_empty?"true":"false",gifts_empty?"true":"false",
           start_button?"true":"false",end_button?"true":"false",control_verified?"true":"false",control_verified?1u:0u,control_verified?1u:0u,control_cache_hit,control_group_hint,truncated,
           discovery_nodes,public_nodes,discovery_cuts,public_cuts,incomplete_rows,tail_windows,rows_emitted,row_quota,cache_hits,
           main_fallback_attempted,main_fallback_nodes,control_checks,(unsigned long long)control_ms,(unsigned long long)cache_ms,(unsigned long long)discovery_ms,(unsigned long long)public_ms,
           viewer_proxy_registered?1u:0u,uid_outcomes[0],uid_outcomes[1],uid_outcomes[2],uid_outcomes[3],uid_outcomes[4],uid_outcomes[5],uid_outcomes[6],uid_recheck_failed,
           target_verified?"true":"false",verified?"true":"false",read_phase,read_step,now()>=deadline?"true":"false");
    return verified ? 0 : target_verified && !panels ? 3 : 2;
}
#endif
