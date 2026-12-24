# SPDX-License-Identifier: GPL-3.0-or-later
"""Optional DualShock 4 rumble: scePadSetVibration relay -> writer -> chip.

The relay, the supervisor's side and the writer's thread are the production
code, in real time. The Bluetooth chip, the reader and the game are models:
the chip answers the USB_FS_* requests the writer makes and records every
report. This shows what would be written and when, not that a pad moves.
"""
import argparse, hashlib, json, os, subprocess, sys, tempfile, zlib
from pathlib import Path

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--payload", type=Path, default=Path(__file__).resolve().parents[2] / "payload")
payload = parser.parse_args().payload.resolve()

USB_HEADER = r'''
#pragma once
#include <stdint.h>
struct usb_gen_descriptor {void *ugd_data;uint16_t ugd_maxlen,ugd_actlen;uint8_t ugd_config_index;};
struct usb_fs_endpoint {void **ppBuffer;uint32_t *pLength;uint32_t nFrames,aFrames;uint16_t flags,timeout,isoc_time_complete;int status;};
struct usb_fs_init {struct usb_fs_endpoint *pEndpoints;uint8_t ep_index_max;};
struct usb_fs_uninit {uint8_t dummy;};
struct usb_fs_open {uint32_t max_bufsize,max_frames;uint16_t max_packet_length;uint8_t dev_index,ep_index,ep_no;};
struct usb_fs_start {uint8_t ep_index;};
struct usb_fs_stop {uint8_t ep_index;};
struct usb_fs_complete {uint8_t ep_index;};
#define USB_FS_FLAG_SINGLE_SHORT_OK 1
#define USB_FS_FLAG_FORCE_SHORT 4
enum {USB_FS_START=1000,USB_FS_STOP,USB_FS_COMPLETE,USB_FS_INIT,USB_FS_UNINIT,USB_FS_OPEN,USB_GET_FULL_DESC};
'''

PROGRAM = r'''
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/ioctl.h>
#include "wireless_ds4.h"
#include "dev/usb/usb_ioctl.h"
#define CHECK(x) do{if(!(x)){fprintf(stderr,"%s line %d: %s\n",scenario,__LINE__,#x);dump();return 1;}}while(0)

static const char *scenario="";
static long now_ms(void){struct timespec t;clock_gettime(CLOCK_MONOTONIC,&t);return t.tv_sec*1000L+t.tv_nsec/1000000;}
static uint64_t now_ns(void){struct timespec t;clock_gettime(4,&t);return (uint64_t)t.tv_sec*1000000000u+(uint64_t)t.tv_nsec;}

/* ---- supervisor ---- */
static char logs[64][256],screens[16][100];
static int n_logs,n_screens;
static void poords4_log(const char *f,...){va_list a;va_start(a,f);if(n_logs<64)vsnprintf(logs[n_logs++],256,f,a);va_end(a);}
static void game_bridge_notify(const char *m){if(n_screens<16)snprintf(screens[n_screens++],100,"%s",m);}
static int logged(const char *t){for(int i=0;i<n_logs;i++)if(strstr(logs[i],t))return 1;return 0;}
static int shown(const char *t){int n=0;for(int i=0;i<n_screens;i++)n+=!!strstr(screens[i],t);return n;}

/* ---- the chip ---- */
typedef struct {long at;unsigned handle;uint8_t large,small,flags;int ended;} Report;
static pthread_mutex_t lock=PTHREAD_MUTEX_INITIALIZER;
static struct {
    int opens,closes,inits,uninits,open_error,gone,stuck,refuse,reads_started,reads_held_after_look;
    int pending[5],cancelled[5];
    unsigned link;uint8_t input_id;unsigned other_link;
    const uint8_t *descriptor;int descriptor_size;
    struct usb_fs_endpoint *ep;
    Report report[2000];int reports;
    uint8_t raw[87];int raw_size,out_ep,command_writes;
} chip;
#define IFACE(n,alt,c,s,p) 9,4,n,alt,0,c,s,p,0
#define EP(addr,kind) 7,5,addr,kind,0,2,0
static const uint8_t descriptor[]={9,2,0,0,1,1,0,0xe0,50,IFACE(0,0,0xe0,1,1),EP(0x81,3),EP(0x01,2),EP(0x82,2),EP(0x02,2),
    IFACE(1,0,0xe0,1,1),EP(0x83,1),EP(0x03,1)};
static const uint8_t command_only[]={9,2,0,0,1,1,0,0xe0,50,IFACE(0,0,0xe0,1,1),EP(0x81,3),EP(0x01,2),EP(0x82,2)};

static int fake_open(const char *path,int flags,...){
    (void)flags;int fd=-1;
    pthread_mutex_lock(&lock);
    if(chip.open_error)errno=chip.open_error;
    else if(strcmp(path,"/dev/ugen0.2"))errno=ENOENT;
    else {chip.opens++;fd=77;memset(chip.pending,0,sizeof chip.pending);}
    pthread_mutex_unlock(&lock);return fd;
}
static int fake_close(int fd){(void)fd;pthread_mutex_lock(&lock);chip.closes++;pthread_mutex_unlock(&lock);return 0;}
static int input_length=79;                       /* HID header and report */
static int input(uint8_t *p,unsigned handle,uint8_t id){
    int n=input_length;
    uint8_t head[]={(uint8_t)handle,(uint8_t)(0x20u|handle>>8),(uint8_t)(n+4),0,(uint8_t)n,0,0x41,0,0xA1,id};
    memset(p,0,(size_t)n+8);memcpy(p,head,sizeof head);return n+8;
}
static int fake_request(unsigned long request,void *arg){
    if(chip.gone){errno=ENXIO;return -1;}
    if(request==USB_GET_FULL_DESC){struct usb_gen_descriptor *d=arg;memcpy(d->ugd_data,chip.descriptor,(size_t)chip.descriptor_size);d->ugd_actlen=(uint16_t)chip.descriptor_size;return 0;}
    if(request==USB_FS_INIT){chip.ep=((struct usb_fs_init*)arg)->pEndpoints;chip.inits++;return 0;}
    if(request==USB_FS_UNINIT){chip.uninits++;return 0;}
    if(request==USB_FS_OPEN){struct usb_fs_open *o=arg;if(o->ep_index==4)chip.out_ep=o->ep_no;return 0;}
    if(request==USB_FS_STOP){int x=((struct usb_fs_stop*)arg)->ep_index;if(chip.pending[x])chip.cancelled[x]=1;return 0;}
    if(request==USB_FS_START){
        int x=((struct usb_fs_start*)arg)->ep_index;
        if(chip.pending[x]){errno=EBUSY;return -1;}
        if(x==4 && chip.refuse){errno=EINVAL;return -1;}
        chip.pending[x]=1;chip.cancelled[x]=0;
        if(x<4)chip.reads_started++;
        else if(chip.reports<2000){
            const uint8_t *p=*chip.ep[x].ppBuffer;
            if(p[8]!=0x52 || p[9]!=0x11 || *chip.ep[x].pLength!=87)chip.command_writes++;
            memcpy(chip.raw,p,87);chip.raw_size=(int)*chip.ep[x].pLength;
            chip.report[chip.reports++]=(Report){now_ms(),(p[0]|p[1]<<8)&0xfffu,p[16],p[15],p[12],0};
        }
        return 0;
    }
    if(request==USB_FS_COMPLETE){
        for(int x=0;x<5;x++){
            if(!chip.pending[x])continue;
            if(chip.cancelled[x])chip.ep[x].status=5;
            else if(x==4){if(chip.stuck)continue;chip.report[chip.reports-1].ended=1;}
            else {
                if(!chip.link)continue;
                int n=0;uint8_t *p=*chip.ep[x].ppBuffer;
                if(chip.other_link)n+=input(p+n,chip.other_link,0x11);
                n+=input(p+n,chip.link,chip.input_id);
                *chip.ep[x].pLength=(uint32_t)n;chip.ep[x].aFrames=1;
            }
            chip.pending[x]=0;((struct usb_fs_complete*)arg)->ep_index=(uint8_t)x;return 0;
        }
        errno=EBUSY;return -1;
    }
    errno=ENOTTY;return -1;
}
static int fake_ioctl(int fd,unsigned long request,...){
    va_list a;va_start(a,request);void *arg=va_arg(a,void*);va_end(a);
    if(fd!=77){errno=EBADF;return -1;}
    pthread_mutex_lock(&lock);int result=fake_request(request,arg);int e=errno;pthread_mutex_unlock(&lock);
    errno=e;return result;
}
#define open fake_open
#define close fake_close
#define ioctl fake_ioctl
#define POORDS4_DS4_RUMBLE_TEST 1
#include "ds4_rumble.h"
#undef open
#undef close
#undef ioctl

/* ---- the reader and the game ---- */
static struct {int present;PoorDS4RumbleStatus s;long ack_at;} pad[4];
static int input_stopped,input_unreadable,input_constant;
static uint64_t input_time;
static long ack_delay=5;
static struct {uint64_t generation;int enabled;PoorDS4GameOutputCommand command;uint64_t published;} game[4];
int wireless_ds4_reader_rumble_status_slot(pid_t p,intptr_t a,unsigned slot,PoorDS4RumbleStatus *out){
    (void)p;(void)a;if(!pad[slot].present)return -1;
    if(pad[slot].s.observed<pad[slot].s.published && now_ms()>=pad[slot].ack_at)
        pad[slot].s.observed=pad[slot].s.applied=pad[slot].s.published;
    *out=pad[slot].s;return 0;
}
int wireless_ds4_remote_reader_read_slot(pid_t p,intptr_t a,unsigned slot,void *out,uint32_t size,uint32_t *seq){
    (void)p;(void)a;ScePadData d;memset(&d,0,sizeof d);if(input_unreadable || !pad[slot].present)return -1;
    if(!input_stopped)input_time=now_ns()/1000;
    d.connected=(uint8_t)pad[slot].s.connected;d.timestamp=input_constant?0:input_time;*seq=1;
    memcpy(out,&d,size<sizeof d?size:sizeof d);return 0;
}
int wireless_ds4_reader_rumble_submit_slot(pid_t p,intptr_t a,unsigned slot,uint8_t large,uint8_t small,const PoorDS4RumbleStatus *b,uint64_t *seq){
    (void)p;(void)a;if(b->epoch!=pad[slot].s.epoch)return -4;
    *seq=++pad[slot].s.published;pad[slot].ack_at=now_ms()+ack_delay;pad[slot].s.effect_active=large || small;return 0;
}
int wireless_ds4_game_rumble_route(pid_t p,intptr_t a,unsigned slot,uint64_t generation,const PoorDS4RumbleStatus *s,int enabled){
    (void)p;(void)a;(void)s;game[slot].generation=generation;game[slot].enabled=enabled;return 0;
}
int wireless_ds4_game_rumble_request(pid_t p,intptr_t a,unsigned slot,PoorDS4GameOutputCommand *c,uint64_t *published){
    (void)p;(void)a;*c=game[slot].command;*published=game[slot].published;return 0;
}
static void connect_pad(unsigned slot,int on){pad[slot].present=1;pad[slot].s.session=9;pad[slot].s.epoch++;
    pad[slot].s.connected=(uint32_t)on;pad[slot].s.effect_active=0;pad[slot].s.handle=40+(int)slot;pad[slot].s.user=1+(int)slot;}
static void vibrate(unsigned slot,uint8_t large,uint8_t small){
    PoorDS4RumbleStatus *s=&pad[slot].s;
    game[slot].command=(PoorDS4GameOutputCommand){.generation=game[slot].generation,.session=s->session,.epoch=s->epoch,
        .sequence=++game[slot].published,.created_at=now_ns(),.handle=s->handle,.user=s->user,.vibration={large,small}};
}
static PoorDS4GameRumbleRelay routes[4];
static int in_game;
static long slowest;
static void run_for(long ms){                    /* the supervisor's loop */
    static long tick;
    for(long end=now_ms()+ms;now_ms()<end;usleep(8000)){
        long before=now_ms();
        ds4_rumble_service(99,0x1000,now_ns()/1000000);
        if(in_game && before-tick>=33){
            tick=before;
            for(int i=0;i<4;i++)poords4_game_rumble_tick(&routes[i],now_ns(),1,0);
            ds4_rumble_feed(routes,now_ns());
        }
        if(now_ms()-before>slowest)slowest=now_ms()-before;
    }
}
static void game_begins(unsigned slots){
    for(unsigned i=0;i<4;i++)poords4_game_rumble_open_slot(&routes[i],99,0x1000,59,0x2000,i,i,(slots&(1u<<i))?1:0);
    in_game=1;
}
static Report last(void){pthread_mutex_lock(&lock);Report r=chip.reports?chip.report[chip.reports-1]:(Report){0};pthread_mutex_unlock(&lock);return r;}
static int count(void){pthread_mutex_lock(&lock);int n=chip.reports;pthread_mutex_unlock(&lock);return n;}
static int reading(void){pthread_mutex_lock(&lock);int n=chip.pending[0]+chip.pending[1]+chip.pending[2]+chip.pending[3];pthread_mutex_unlock(&lock);return n;}
static void set_int(int *field,int value){pthread_mutex_lock(&lock);*field=value;pthread_mutex_unlock(&lock);}
static void set_link(unsigned link,uint8_t id,unsigned other){pthread_mutex_lock(&lock);chip.link=link;chip.input_id=id;chip.other_link=other;pthread_mutex_unlock(&lock);}
static void dump(void){
    for(int i=0;i<n_logs;i++)fputs(logs[i],stderr);
    for(int i=0;i<n_screens;i++)fprintf(stderr,"screen: %s\n",screens[i]);
    pthread_mutex_lock(&lock);
    fprintf(stderr,"opens=%d closes=%d reports=%d slowest=%ld\n",chip.opens,chip.closes,chip.reports,slowest);
    for(int i=chip.reports>12?chip.reports-12:0;i<chip.reports;i++)fprintf(stderr," %ld link=%x %u/%u\n",chip.report[i].at%100000,chip.report[i].handle,chip.report[i].large,chip.report[i].small);
    pthread_mutex_unlock(&lock);
}
/* Start-up vibration: felt once, then the motors are stopped. */
static int ready(unsigned link){
    set_link(link,0x11,0);connect_pad(0,1);ds4_rumble_start();run_for(1300);
    CHECK(chip.opens==1 && chip.out_ep==0x02 && !chip.command_writes);
    CHECK(shown("rumble ready")==1 && !reading());
    CHECK(chip.report[0].large==200 && chip.report[0].small==200 && chip.report[0].handle==link);
    CHECK(count()>=10 && count()<=16 && !last().large && !last().small);
    for(int i=0;i<3;i++)CHECK(!chip.report[chip.reports-1-i].large);
    return 0;
}

static int normal(void){
    CHECK(!ready(0x045));
    int before=count();run_for(200);CHECK(count()==before);              /* silent when nothing turns */
    game_begins(1);run_for(100);
    /* A short pulse, as a game sends for a shot. */
    vibrate(0,50,0);run_for(100);
    CHECK(last().large==50 && last().small==0 && last().handle==0x045 && last().flags==3);
    vibrate(0,0,0);run_for(300);CHECK(!last().large);
    int stops=0;for(int i=chip.reports-1;i>=0 && !chip.report[i].large && !chip.report[i].small;i--)stops++;
    CHECK(stops==3);
    /* A game sets a value once and leaves it: it lasts, at a modest rate. */
    vibrate(0,120,80);before=count();long t=now_ms();run_for(1000);
    CHECK(last().large==120 && last().small==80 && now_ms()-last().at<=80);
    CHECK(count()-before>=10 && (count()-before)*1000/(now_ms()-t)<=21);
    for(int i=before;i<chip.reports;i++)CHECK(chip.report[i].large==120);
    /* The menu in front. */
    for(int i=0;i<4;i++)routes[i].muted=1;
    run_for(100);CHECK(!last().large && !last().small);
    for(int i=0;i<4;i++){routes[i].muted=0;routes[i].resume_after=now_ns();}
    run_for(100);CHECK(!last().large);
    vibrate(0,90,0);run_for(100);CHECK(last().large==90);
    /* The menu again, while the reader has not answered the last command. */
    ack_delay=600;run_for(300);CHECK(last().large==90 && routes[0].pending);
    routes[0].muted=1;run_for(100);CHECK(!last().large && routes[0].pending);
    ack_delay=5;run_for(500);routes[0].muted=0;routes[0].resume_after=now_ns();
    vibrate(0,90,0);run_for(100);CHECK(last().large==90);
    /* The supervisor hangs: the writer stops by itself. */
    usleep(400000);CHECK(!last().large);
    run_for(100);CHECK(last().large==90);
    /* The session ends. */
    in_game=0;ds4_rumble_feed(NULL,now_ns());run_for(100);CHECK(!last().large);
    CHECK(logged("session vibrations=") && logged("strongest=120/80"));
    /* The pad reconnects on another link: found again, no second start-up vibration. */
    pad[0].s.connected=0;pad[0].s.epoch++;run_for(300);
    set_link(0x046,0x11,0);connect_pad(0,1);before=count();run_for(700);
    CHECK(count()==before+3 && !last().large && !reading());            /* only stops */
    game_begins(1);run_for(50);vibrate(0,60,10);run_for(100);
    CHECK(last().handle==0x046 && last().large==60 && last().small==10 && shown("rumble ready")==1);
    /* So short a break that nobody saw the pad gone: only its epoch tells. */
    set_link(0x048,0x11,0);connect_pad(0,1);run_for(700);
    vibrate(0,70,0);run_for(150);CHECK(last().handle==0x048 && last().large==70);
    CHECK(chip.opens==1 && !chip.command_writes);
    /* Quit with a motor turning: stopped, delivered, closed. */
    ds4_rumble_quit();long asked=now_ms();
    while(!g_btw.done && now_ms()-asked<1000)usleep(1000);
    CHECK(now_ms()-asked<200);
    CHECK(!last().large && !last().small && last().ended && chip.uninits==1 && chip.closes==1);
    before=count();ds4_rumble_feed(routes,now_ns());ds4_rumble_stop();CHECK(count()==before && slowest<40);
    pthread_mutex_lock(&lock);printf("frame=");for(int i=0;i<chip.raw_size;i++)printf("%02x",chip.raw[i]);printf("\n");pthread_mutex_unlock(&lock);
    return 0;
}
static int off(void){
    set_link(0x045,0x11,0);connect_pad(0,1);ds4_rumble_start();game_begins(1);vibrate(0,200,200);run_for(300);
    CHECK(!g_btw.started && !chip.opens && !chip.reports && logged("DS4 RUMBLE off"));
    ds4_rumble_quit();ds4_rumble_stop();return 0;
}
/* Two pads: never guess which link is whose. */
static int two(void){
    set_link(0x045,0x11,0x047);connect_pad(0,1);connect_pad(1,1);ds4_rumble_start();run_for(600);
    CHECK(!chip.opens && logged("pads=2 serving slot=-1"));
    connect_pad(0,0);set_link(0x047,0x11,0);run_for(1300);
    CHECK(shown("rumble ready")==1 && last().handle==0x047);
    /* The other one returns: only the pad that is known gets reports. */
    set_link(0x045,0x11,0x047);connect_pad(0,1);run_for(400);
    game_begins(3);run_for(50);int before=count();
    vibrate(0,111,0);run_for(150);CHECK(count()==before);
    vibrate(1,77,0);run_for(150);CHECK(last().large==77 && last().handle==0x047);
    for(int i=before;i<chip.reports;i++)CHECK(chip.report[i].large!=111);
    ds4_rumble_stop();CHECK(!last().large && chip.closes==1);return 0;
}
/* The reader knows one pad, the chip shows two. */
static int mixed(void){
    set_link(0x045,0x11,0x047);connect_pad(0,1);ds4_rumble_start();run_for(700);
    CHECK(!chip.reports && logged("mixed=1"));ds4_rumble_stop();CHECK(chip.closes==1);return 0;
}
static int other_pad(void){
    set_link(0x045,0x31,0);connect_pad(0,1);ds4_rumble_start();run_for(7800);
    CHECK(!chip.reports && !reading() && shown("not found")==1 && logged("look=3") && !logged("look=4") && logged("id=0x31"));
    int reads=chip.reads_started;run_for(3500);CHECK(chip.reads_started==reads);
    ds4_rumble_stop();return 0;
}
/* Short reports, or 0x11 of another length: some other device. */
static int minimal(void){
    input_length=11;set_link(0x045,0x01,0);connect_pad(0,1);ds4_rumble_start();run_for(700);
    CHECK(!chip.reports && logged("minimal=69"));ds4_rumble_stop();return 0;
}
static int wrong_size(void){
    input_length=40;set_link(0x045,0x11,0);connect_pad(0,1);ds4_rumble_start();run_for(700);
    CHECK(!chip.reports && logged("id=0x11"));ds4_rumble_stop();return 0;
}
/* The pad drops off with a motor turning. Packets for a link that no longer
 * answers would pile up in the chip, so nothing is written, not even a stop. */
static int dropped(void){
    CHECK(!ready(0x045));game_begins(1);run_for(50);vibrate(0,100,0);run_for(300);CHECK(last().large==100);
    input_stopped=1;run_for(300);int before=count();
    run_for(200);vibrate(0,0,0);run_for(300);CHECK(count()==before && logged("input stopped"));
    /* Only out of reach for a moment: it gets the present value at once. */
    input_stopped=0;run_for(100);CHECK(count()>before && !last().large && !logged("look=1 link=0x046"));
    /* For longer: its link is looked for again, and first it is told to stop. */
    vibrate(0,100,0);run_for(300);CHECK(last().large==100);
    input_stopped=1;run_for(300);before=count();vibrate(0,0,0);run_for(1200);CHECK(count()==before);
    set_link(0x046,0x11,0);input_stopped=0;run_for(700);
    CHECK(logged("look=1 link=0x046") && count()==before+3 && !last().large);
    for(int i=before;i<chip.reports;i++)CHECK(chip.report[i].handle==0x046);
    vibrate(0,110,0);run_for(150);CHECK(last().large==110 && last().handle==0x046 && shown("rumble ready")==1);
    /* Gone for good. Shutdown writes nothing to it either. */
    input_stopped=1;run_for(300);before=count();ds4_rumble_stop();
    CHECK(count()==before && chip.closes==1);return 0;
}
/* The reader hangs: no answer to the last command, no sample. The pad may be
 * well, so the motors must stop. The relay's own path ends after a second. */
static int reader_hangs(void){
    CHECK(!ready(0x045));game_begins(1);run_for(50);vibrate(0,100,0);run_for(100);CHECK(last().large==100);
    ack_delay=100000;run_for(300);input_unreadable=1;run_for(1000);
    CHECK(routes[0].pending && !last().large && last().ended);ds4_rumble_stop();return 0;
}
/* Samples without a usable time must not silence the writer. */
static int no_time(void){
    input_constant=1;CHECK(!ready(0x045));game_begins(1);run_for(300);vibrate(0,100,0);run_for(500);
    CHECK(last().large==100 && now_ms()-last().at<100);ds4_rumble_stop();CHECK(!last().large);return 0;
}
/* A pad that sends nothing: the reads are called back, then tried again. */
static int silent(void){
    connect_pad(0,1);ds4_rumble_start();run_for(800);
    CHECK(chip.reads_started && !reading() && !g_btw.done && logged("look=1") && !chip.reports);
    set_link(0x045,0x11,0);run_for(4000);CHECK(shown("rumble ready")==1 && last().handle==0x045);
    ds4_rumble_stop();return 0;
}
static int stuck(void){
    CHECK(!ready(0x045));game_begins(1);run_for(50);set_int(&chip.stuck,1);
    vibrate(0,100,0);run_for(3500);
    CHECK(g_btw.done && chip.closes==1 && chip.opens==1 && shown("rumble stopped")==1 && slowest<40);
    CHECK(routes[0].enabled && !routes[0].failed);                       /* the rest goes on */
    ds4_rumble_stop();return 0;
}
static int refused(void){
    CHECK(!ready(0x045));game_begins(1);run_for(50);set_int(&chip.refuse,1);
    vibrate(0,100,0);run_for(2600);
    CHECK(g_btw.done && chip.closes==1 && chip.opens==1 && shown("rumble stopped")==1);ds4_rumble_stop();return 0;
}
static int gone(void){
    CHECK(!ready(0x045));game_begins(1);run_for(50);set_int(&chip.gone,1);
    vibrate(0,100,0);run_for(400);
    CHECK(g_btw.done && chip.closes==1 && chip.opens==1 && logged("dead=1"));
    int before=chip.opens;run_for(500);CHECK(chip.opens==before);ds4_rumble_stop();return 0;
}
static int no_acl(void){
    chip.descriptor=command_only;chip.descriptor_size=sizeof command_only;
    set_link(0x045,0x11,0);connect_pad(0,1);ds4_rumble_start();run_for(300);
    CHECK(g_btw.done && !chip.inits && !chip.reports && chip.closes==chip.opens && shown("not available")==1 && logged("0.2=x"));
    ds4_rumble_stop();return 0;
}
static int denied(void){
    chip.open_error=EPERM;connect_pad(0,1);ds4_rumble_start();run_for(300);
    CHECK(g_btw.done && !chip.opens && logged("0.2=1") && shown("not available")==1);ds4_rumble_stop();return 0;
}
int main(int argc,char **argv){
    static const struct {const char *name;int (*run)(void);} all[]={{"normal",normal},{"off",off},{"two",two},{"mixed",mixed},
        {"other_pad",other_pad},{"minimal",minimal},{"wrong_size",wrong_size},{"dropped",dropped},{"reader_hangs",reader_hangs},{"no_time",no_time},{"silent",silent},{"stuck",stuck},{"refused",refused},{"gone",gone},{"no_acl",no_acl},{"denied",denied}};
    chip.descriptor=descriptor;chip.descriptor_size=sizeof descriptor;
    for(unsigned i=0;argc>1 && i<sizeof all/sizeof all[0];i++)
        if(!strcmp(all[i].name,argv[1])){scenario=argv[1];return all[i].run();}
    for(unsigned i=0;i<sizeof all/sizeof all[0];i++)puts(all[i].name);
    return argc>1;
}
'''

with tempfile.TemporaryDirectory(prefix="poords4-ds4-rumble-") as temporary:
    root = Path(temporary)
    (root / "dev/usb").mkdir(parents=True)
    (root / "dev/usb/usb.h").write_text("#pragma once\n")
    (root / "dev/usb/usb_ioctl.h").write_text(USB_HEADER)
    for name in ("on", "off"):
        (root / name).mkdir()
    (root / "on/ds4-rumble").touch()
    (root / "check.c").write_text(PROGRAM, encoding="utf-8")
    cc = os.environ.get("POORDS4_HOST_CC", "gcc")
    extra = os.environ.get("POORDS4_RUMBLE_TEST_CFLAGS", "").split()
    groups, frame, build_error = {}, None, ""
    for name in ("on", "off"):
        built = subprocess.run([cc, "-std=gnu11", "-O2", "-Wall", "-Wextra", *extra, "-I", str(root), "-I", str(payload),
                                "-DPOORDS4_DATA_DIR=\"%s\"" % (root / name), str(root / "check.c"),
                                "-o", str(root / (name + ".exe")), "-lpthread"], capture_output=True, text=True)
        build_error += built.stderr if built.returncode else ""
    if not build_error:
        names = subprocess.run([str(root / "on.exe")], capture_output=True, text=True, check=True).stdout.split()
        # Each case is its own process: the writer runs once per process.
        runs = {n: subprocess.Popen([str(root / ("off.exe" if n == "off" else "on.exe")), n], text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE) for n in names}
        for n, process in runs.items():
            out, err = process.communicate(timeout=60)
            groups[n] = {"compiled": True, "passed": process.returncode == 0, "error": err[-3000:]}
            if "frame=" in out:
                frame = bytes.fromhex(out.split("frame=")[1].split()[0])
        crc = bool(frame) and len(frame) == 87 and \
            int.from_bytes(frame[83:87], "little") == zlib.crc32(b"\xa2" + frame[9:83])
        groups["report_crc_matches_zlib"] = {"compiled": True, "passed": crc}
    passed = bool(groups) and all(g["passed"] for g in groups.values())
    print(json.dumps({"compiled": not build_error, "passed": passed, "groups": groups, "error": build_error[-4000:],
                      "sources": {n: hashlib.sha256((payload / n).read_bytes()).hexdigest()
                                  for n in ("ds4_bt_writer.h", "ds4_rumble.h", "game_rumble_relay.h")},
                      "console_contacted": False, "physical_rumble_verified": False}, indent=2))
sys.exit(0 if passed else 1)
