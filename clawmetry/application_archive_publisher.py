"""One bounded archive advance; the daemon worker owns scheduling and opt-in."""
from __future__ import annotations

import time

from clawmetry.application_archive_builder import prepare,renewal_before
from clawmetry.application_archive_limits import ArchivePreparationBudgetError,ArchiveBindingError
from clawmetry.application_archive_transport import ArchiveTransportError


def advance(store,namespace,secret,client,*,retention_days,now=None,batch_size=4,max_uploads=16,budget_seconds=5):
    now=time.time() if now is None else now
    deadline=time.monotonic()+max(1,min(15,budget_seconds))
    try:
        source=store.archive_changes(namespace,limit=8)
    except ArchiveBindingError:
        return {'state':'paused','message':'Archive publishing is paused. Enable it again explicitly before uploading.','delay':60}
    pending=store.archive_pending(namespace)
    if pending and any(obj['stage']!='ready' and obj['next_try']>now for obj in pending['objects']):
        return {'state':'waiting','message':'Prepared history is waiting to retry its destination.','delay':30}
    try:
        remote=client.scope()
        source=store.archive_changes(namespace,limit=8)
        binding=source['binding']
        retention_days=remote.get('retention_days',retention_days)
        if retention_days is not None and (type(retention_days) is not int or not 1<=retention_days<=3650):
            raise ValueError('The archive destination returned an invalid admission limit.')
        if remote.get('status')!='active' or any(remote.get(key)!=binding[key] for key in ('scope_id','epoch','key_version')):
            raise ArchiveTransportError(403)
        expected=(remote.get('head_id')==source['root_id'] and remote.get('revision')==source['remote_revision'])
        lost_ack=bool(pending and remote.get('head_id')==pending['root_id'] and remote.get('revision')==str(int(pending['expected_revision'])+1))
        if not (expected or lost_ack):raise ArchiveTransportError(409)
        if pending and any(obj['expires_at'] is not None and obj['expires_at']<=now for obj in pending['objects']):
            store.archive_abandon_expired(namespace,remote,now=now)
            pending=None
        elif pending and lost_ack:
            # Publication was sent only after all durable local ready receipts.
            store.archive_commit_publication(namespace,pending['publication_id'],remote)
            pending=None
        store.archive_seed(limit=500)
        store.archive_expire(namespace,now=now)
        source=store.archive_changes(namespace,limit=8)
        removed=0
        while removed<8 and time.monotonic()<deadline:
            retirement=store.archive_begin_retirement(namespace)
            if not retirement:break
            receipt=client.retire(retirement['object_id'],retirement['after_revision'])
            store.archive_finish_retirement(namespace,retirement['object_id'],receipt)
            removed+=1
        if time.monotonic()>=deadline:
            return {'state':'removing','message':'Replaced history pages are being removed.','delay':5}
        metrics={}
        if pending is None and (source['changes'] or source['root_id'] is None or source['seed_complete']!=source['published_seed_complete']
                                or source['conversation_backfill_complete']!=source['published_conversation_complete']
                                or store.archive_renewals_due(namespace,renewal_before(now,retention_days))):
            selected=max(1,min(8,int(batch_size)))
            while True:
                try:
                    metrics=prepare(store,namespace,secret,retention_days=retention_days,now=now,
                                    batch_size=selected,return_metrics=True)
                    break
                except ArchivePreparationBudgetError:
                    # No durable preparation may be replaced by a smaller batch.
                    if store.archive_pending(namespace) or selected==1:raise
                    selected=max(1,selected//2)
            pending=store.archive_pending(namespace)
        uploaded=0
        if pending:
            for obj in pending['objects']:
                if obj['stage']=='ready':continue
                if time.monotonic()>=deadline or uploaded>=max_uploads:
                    return {'state':'uploading','message':'History pages are uploading. Coverage advances after acknowledgement.','delay':5,**metrics}
                try:
                    receipt=client.upload(obj)
                    store.archive_record_ready(namespace,pending['publication_id'],obj['object_id'],receipt)
                except ArchiveTransportError as error:
                    store.archive_record_retry(namespace,obj['object_id'],delay=60 if error.reason=='archive_capacity' else 30)
                    raise
                uploaded+=1
            if time.monotonic()>=deadline:
                return {'state':'uploading','message':'History pages are ready. The catalog is waiting to publish.','delay':5,**metrics}
            receipt=client.publish(pending['root_id'],pending['expected_revision'])
            store.archive_commit_publication(namespace,pending['publication_id'],receipt)
            return {'state':'published','message':'This archive publication is acknowledged. Newer recorded work may still be uploading.','delay':5,**metrics}
        if removed==8:
            return {'state':'removing','message':'Replaced history pages are being removed.','delay':5}
        if not source['seed_complete']:
            return {'state':'preparing','message':'Retained history is still being prepared. Uploaded coverage is partial.','delay':5}
        return {'state':'idle','message':'Acknowledged history is up to date with the captured source.','delay':60}
    except ArchiveTransportError as error:
        if error.reason=='local_pause':
            return {'state':'paused','message':'Encrypted history publishing was paused or replaced by a newer choice.','delay':60}
        if error.reason=='archive_capacity':
            return {'state':'waiting','message':'History uploads reached the workspace upload or storage allowance. Prepared pages remain on this machine; existing history is still readable. Try later or contact support to increase the allowance.','delay':60}
        if error.reason=='retention_reprepare':
            if store.archive_abandon_expired(namespace,remote,now=now,retention_limit_days=error.retention_days):
                return {'state':'preparing','message':'The upload retention limit changed. Unpublished history is being rebuilt locally.','delay':5}
            return {'state':'waiting','message':'Check this machine clock and its current archive retention limit before retrying.','delay':30}
        if error.status in (401,403,409):
            store.archive_revoke_binding(namespace)
            return {'state':'paused','message':'Archive access or its destination changed. Enable it again explicitly before uploading.','delay':60}
        return {'state':'waiting','message':'Encrypted history could not reach its destination. Prepared pages remain on this machine.','delay':30}
