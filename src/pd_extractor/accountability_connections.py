"""Bounded, process-local connection reuse. Never retries a transaction."""
import queue
import threading
import time


class ConnectionPool:
    def __init__(self,connect,maximum=8):
        self.connect=connect;self.maximum=maximum
        self.idle=queue.LifoQueue();self.lock=threading.Lock();self.count=0

    def __call__(self):
        while True:
            try:c,returned=self.idle.get_nowait()
            except queue.Empty:
                with self.lock:
                    create=self.count<self.maximum
                    if create:self.count+=1
                if create:
                    try:return Borrowed(self,self.connect())
                    except Exception:
                        with self.lock:self.count-=1
                        raise
                c,returned=self.idle.get(timeout=15)
            if time.monotonic()-returned>300 or self.broken(c):
                self.discard(c);continue
            return Borrowed(self,c)

    @staticmethod
    def broken(c):
        raw=getattr(c,'_connection',c)
        return bool(getattr(raw,'closed',False) or getattr(raw,'broken',False))

    def discard(self,c):
        try:c.close()
        finally:
            with self.lock:self.count-=1

    def release(self,c):
        try:
            if self.broken(c):self.discard(c);return
            c.rollback()
        except Exception:self.discard(c);return
        self.idle.put((c,time.monotonic()))


class Borrowed:
    backend='postgresql'
    def __init__(self,pool,c):self.pool=pool;self.c=c
    def execute(self,*a,**k):return self.c.execute(*a,**k)
    def executemany(self,*a,**k):return self.c.executemany(*a,**k)
    def commit(self):return self.c.commit()
    def rollback(self):return self.c.rollback()
    def pipeline(self):return self.c._connection.pipeline()
    def close(self):
        if self.c is not None:
            c,self.c=self.c,None;self.pool.release(c)
