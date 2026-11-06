/* Synthetic COM object only: exercises the actual helper's ABI prefix and
 * cleanup; it does not establish that an official Wine row supplies a UID. */
#include <assert.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef int32_t HRESULT;
typedef uint32_t ULONG;
typedef unsigned short WCHAR,USHORT;
typedef short SHORT;
typedef unsigned int UINT;
typedef WCHAR *BSTR;
typedef struct { unsigned long a; unsigned short b,c; unsigned char d[8]; } IID;
typedef const IID *REFIID;
typedef struct { int placeholder; } IAccessible,IServiceProvider;
#define STDMETHODCALLTYPE
#define S_OK 0
#define S_FALSE 1
#define E_FAIL (-1)
#define SUCCEEDED(value) ((value)>=0)
#define FAILED(value) ((value)<0)
#define SecureZeroMemory(ptr,size) memset(ptr,0,size)
static const IID ACC={0},SERVICE={0};
static int mode,allocated,released,queries,attribute_calls;
static int services_acquired,services_released,doms_acquired,doms_released;
static IServiceProvider service;
static BSTR string(const WCHAR *value) {
    unsigned length=0;while(value[length])length++;
    BSTR result=malloc((length+1)*sizeof(WCHAR));assert(result);
    memcpy(result,value,(length+1)*sizeof(WCHAR));allocated++;return result;
}
static unsigned SysStringLen(BSTR value) { unsigned length=0;while(value[length])length++;return length; }
static void SysFreeString(BSTR value) { released++;free(value); }
static HRESULT IAccessible_QueryInterface(IAccessible *acc,REFIID iid,void **out) {
    (void)acc;(void)iid;*out=mode==1?NULL:&service;
    if(*out)services_acquired++;
    return mode==1?E_FAIL:S_OK;
}
static HRESULT IServiceProvider_QueryService(IServiceProvider *,REFIID,REFIID,void **);
static void IServiceProvider_Release(IServiceProvider *value) { assert(value==&service);services_released++; }
#include "../../visible_viewer_uid.h"

static ULONG release(VisibleDomNode *node) { (void)node;doms_released++;return 1; }
static HRESULT node_info(VisibleDomNode *node,BSTR *tag,SHORT *ns,BSTR *value,UINT *children,UINT *unique,USHORT *type) {
    (void)node;*tag=string(mode==2?u"span":u"a");*ns=0;*value=string(u"discarded value");
    *children=1;*unique=17;*type=1;return mode==9?E_FAIL:S_OK;
}
static HRESULT attributes(VisibleDomNode *node,USHORT limit,BSTR *names,SHORT *ns,BSTR *values,USHORT *count) {
    (void)node;assert(limit==32);attribute_calls++;
    *count=mode==3?0:mode==4?32:mode==5?2:1;
    for(unsigned i=0;i<*count;i++) {
        names[i]=string(u"data-uid");values[i]=string(mode==6?u"0":u"18446744073709551615");ns[i]=mode==7?1:0;
    }
    return mode==8?S_FALSE:S_OK;
}
static const struct VisibleDomVtbl vtable={NULL,NULL,release,node_info,attributes};
static VisibleDomNode node={&vtable};
static HRESULT IServiceProvider_QueryService(IServiceProvider *value,REFIID sid,REFIID iid,void **out) {
    assert(value==&service);assert(sid==&ACC);assert(iid==&VISIBLE_DOM_NODE);queries++;
    *out=mode==10?NULL:&node;
    if(*out)doms_acquired++;
    return mode==10?E_FAIL:S_OK;
}
int main(void) {
    IAccessible anchor={0};char output[21];HRESULT query=E_FAIL,provided=E_FAIL;
    assert(visible_dom_interface_supported(&anchor));assert(queries==1);assert(attribute_calls==0);
    assert(visible_dom_interface_status(&anchor,&query,&provided));
    assert(query==S_OK && provided==S_OK && attribute_calls==0);
    assert(visible_viewer_uid(&anchor,output));assert(!strcmp(output,"18446744073709551615"));
    assert(visible_uid_last_failure==0);
    assert(allocated==released);
    for(mode=1;mode<=10;mode++) {
        memset(output,'x',sizeof(output));
        assert(!visible_viewer_uid(&anchor,output));
        const unsigned expected[]={0,1,3,5,4,6,6,6,4,2,1};
        assert(visible_uid_last_failure==expected[mode]);
        for(unsigned i=0;i<sizeof(output);i++)assert(output[i]==0);
        assert(allocated==released);
        assert(services_acquired==services_released && doms_acquired==doms_released);
    }
    assert(!visible_viewer_uid(NULL,output));
    assert(!visible_dom_interface_supported(NULL));
    mode=1;assert(!visible_dom_interface_status(&anchor,&query,&provided));
    assert(query==E_FAIL && provided==E_FAIL);
    assert(allocated==released);
    assert(services_acquired==services_released && doms_acquired==doms_released);
    return 0;
}
