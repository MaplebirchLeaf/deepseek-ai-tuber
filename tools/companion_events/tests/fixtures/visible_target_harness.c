/* The production ownership functions with synthetic kernel process objects. */
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <assert.h>
typedef uint16_t WCHAR;
typedef unsigned DWORD;
typedef uintptr_t HWND;
struct Process {int alive,wait_failed,bad_image;};
typedef struct Process *HANDLE;
#define PROCESS_QUERY_LIMITED_INFORMATION 0x1000u
#define SYNCHRONIZE 0x100000u
#define FALSE 0
#define WAIT_OBJECT_0 0u
#define WAIT_TIMEOUT 258u
#define WAIT_FAILED 0xffffffffu
#define GA_ROOT 2
#define GA_ROOTOWNER 3
static HWND root=1;
static DWORD process_id,root_pid=101,host_pid=101;
static WCHAR image_path[2048]=u"Z:\\trusted\\companion.exe";
static struct Process original={1,0,0},replacement={1,0,0};
static HANDLE current_process=&original;
HANDLE target_process;
static unsigned opens,queries,closes,handles;
static DWORD last_rights;
static int invalid_window,bad_ancestor,bad_owner,denied,query_failed,kill_on_query,pid_change_on_query;
static double instant=10,deadline=20;
static double now(void) {return instant;}
static int equal(const WCHAR *a,const WCHAR *b) {unsigned i=0;while(a[i]&&a[i]==b[i])i++;return a[i]==b[i];}
static int IsWindow(HWND window) {return !invalid_window && (window==1 || window==2);}
static DWORD GetWindowThreadProcessId(HWND window,DWORD *pid) {*pid=window==root ? root_pid : host_pid;return *pid ? 1 : 0;}
static inline DWORD WaitForSingleObject(HANDLE handle,DWORD wait) {
    assert(wait==0);
    return handle->wait_failed ? WAIT_FAILED : handle->alive ? WAIT_TIMEOUT : WAIT_OBJECT_0;
}
static HWND GetAncestor(HWND window,unsigned mode) {
    (void)window;
    return bad_ancestor || (mode==GA_ROOTOWNER && bad_owner) ? 3 : root;
}
static HANDLE OpenProcess(DWORD rights,int inherit,DWORD pid) {
    assert(!inherit);opens++;last_rights=rights;
    assert(rights==PROCESS_QUERY_LIMITED_INFORMATION || rights==(PROCESS_QUERY_LIMITED_INFORMATION|SYNCHRONIZE));
    if(denied || pid!=101)return NULL;
    handles++;return current_process;
}
static int QueryFullProcessImageNameW(HANDLE process,DWORD flags,WCHAR *out,DWORD *length) {
    assert(process && flags==0 && *length==2048);queries++;
    if(query_failed)return 0;
    const WCHAR *path=process->bad_image ? u"Z:\\untrusted\\other.exe" : image_path;
    unsigned n=0;while(path[n])n++;
    memcpy(out,path,(n+1)*sizeof(WCHAR));*length=n;
    if(kill_on_query)process->alive=0;
    if(pid_change_on_query)root_pid=102;
    return 1;
}
static void CloseHandle(HANDLE process) {assert(process && handles>0);handles--;closes++;}
/*@OWNERSHIP@*/
int main(void) {
    assert(owned(root));assert(opens==1 && queries==1 && closes==1 && !handles);
    /*@BIND@*/
    unsigned bound_opens=opens,bound_queries=queries,bound_closes=closes;
    for(unsigned i=0;i<200;i++)assert(target(2));
    if(opens!=bound_opens || queries!=bound_queries || closes!=bound_closes)return 10;
    /*@LEASE_CHECKS@*/
    return 0;
}
