//! Zero-allocation `#![no_std]` core for BLE Mesh AD Type `0x2A` framing,
//! bounded ring queuing, adaptive burst compression, and non-blocking GAP TX scheduling.

#![cfg_attr(not(any(test, feature = "std")), no_std)]

pub const AD_TYPE_MESH_MESSAGE: u8 = 0x2A;
pub const MIN_MESH_PDU_LEN: usize = 14;
pub const MAX_MESH_PDU_LEN: usize = 29;
pub const MAX_BLE_ADV_LEN: usize = 31;
pub const DEFAULT_QUEUE_CAP: usize = 16;
pub const ADAPTIVE_BURST_QUEUE_THRESHOLD: usize = 4;

/// Validate a raw SIG Mesh Network PDU for `AD Type 0x2A` (14..=29 bytes).
#[inline]
pub const fn validate_mesh_pdu(pdu: &[u8]) -> bool {
    pdu.len() >= MIN_MESH_PDU_LEN && pdu.len() <= MAX_MESH_PDU_LEN
}

/// Build an LTV BLE AD payload `[len = 1 + pdu.len(), 0x2A, pdu...]`.
/// Returns total ADV payload length (`2 + pdu.len() <= 31`) or `None` if invalid.
#[inline]
pub fn encode_mesh_adv_ltv(pdu: &[u8], out: &mut [u8; MAX_BLE_ADV_LEN]) -> Option<u8> {
    if !validate_mesh_pdu(pdu) {
        return None;
    }
    let total = 2 + pdu.len();
    if total > MAX_BLE_ADV_LEN {
        return None;
    }
    out[0] = (1 + pdu.len()) as u8;
    out[1] = AD_TYPE_MESH_MESSAGE;
    let mut i = 0;
    while i < pdu.len() {
        out[2 + i] = pdu[i];
        i += 1;
    }
    Some(total as u8)
}

/// Fixed-size BLE Mesh `0x2A` advertisement frame (zero heap allocation).
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AdvFrame {
    pub pdu: [u8; MAX_MESH_PDU_LEN],
    pub pdu_len: u8,
    pub repeat: u8,
    pub duration_ms: u16,
}

impl Default for AdvFrame {
    fn default() -> Self {
        Self::empty()
    }
}

impl AdvFrame {
    pub const fn empty() -> Self {
        Self {
            pdu: [0u8; MAX_MESH_PDU_LEN],
            pdu_len: 0,
            repeat: 1,
            duration_ms: 0,
        }
    }

    pub fn new(pdu_slice: &[u8], duration_ms: u16, repeat: u8) -> Option<Self> {
        if !validate_mesh_pdu(pdu_slice) {
            return None;
        }
        let mut frame = Self::empty();
        frame.pdu[..pdu_slice.len()].copy_from_slice(pdu_slice);
        frame.pdu_len = pdu_slice.len() as u8;
        frame.duration_ms = if duration_ms == 0 {
            0
        } else {
            duration_ms.clamp(20, 500)
        };
        frame.repeat = repeat.clamp(1, 5);
        Some(frame)
    }

    #[inline]
    pub fn pdu_bytes(&self) -> &[u8] {
        let len = (self.pdu_len as usize).min(MAX_MESH_PDU_LEN);
        &self.pdu[..len]
    }

    #[inline]
    pub fn to_adv_raw(&self, out: &mut [u8; MAX_BLE_ADV_LEN]) -> Option<u8> {
        encode_mesh_adv_ltv(self.pdu_bytes(), out)
    }
}

/// Fixed-capacity ring buffer with O(1) push/pop, oldest-overwrite, and explicit drop accounting.
#[derive(Clone, Debug)]
pub struct StaticRingQueue<T: Copy, const N: usize> {
    slots: [T; N],
    head: usize,
    count: usize,
    dropped: u32,
}

impl<T: Copy, const N: usize> StaticRingQueue<T, N> {
    pub const fn new(zero: T) -> Self {
        Self {
            slots: [zero; N],
            head: 0,
            count: 0,
            dropped: 0,
        }
    }

    #[inline]
    pub const fn len(&self) -> usize {
        self.count
    }

    #[inline]
    pub const fn is_empty(&self) -> bool {
        self.count == 0
    }

    #[inline]
    pub const fn is_full(&self) -> bool {
        self.count >= N
    }

    #[inline]
    pub const fn dropped_count(&self) -> u32 {
        self.dropped
    }

    #[inline]
    pub fn record_drop(&mut self) {
        self.dropped = self.dropped.saturating_add(1);
    }

    #[inline]
    pub fn clear(&mut self) {
        self.head = 0;
        self.count = 0;
    }

    #[inline]
    pub fn peek(&self) -> Option<&T> {
        if self.count == 0 || N == 0 {
            None
        } else {
            Some(&self.slots[self.head])
        }
    }

    /// Push element; if full, overwrite the oldest entry and increment `dropped`.
    /// Returns `true` if appended cleanly, `false` if an existing entry was overwritten.
    #[inline]
    pub fn push_overwrite(&mut self, item: T) -> bool {
        if N == 0 {
            self.dropped = self.dropped.saturating_add(1);
            return false;
        }
        if self.count >= N {
            let slot = self.head;
            self.head = (self.head + 1) % N;
            self.slots[slot] = item;
            self.dropped = self.dropped.saturating_add(1);
            false
        } else {
            let slot = (self.head + self.count) % N;
            self.slots[slot] = item;
            self.count += 1;
            true
        }
    }

    #[inline]
    pub fn pop(&mut self) -> Option<T> {
        if self.count == 0 || N == 0 {
            return None;
        }
        let item = self.slots[self.head];
        self.head = (self.head + 1) % N;
        self.count -= 1;
        Some(item)
    }

    pub fn peek_tail(&self) -> Option<&T> {
        if self.count == 0 || N == 0 {
            None
        } else {
            let idx = (self.head + self.count - 1) % N;
            Some(&self.slots[idx])
        }
    }
}

#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum BurstPhase {
    Idle = 0,
    ConfiguringData = 1,
    Starting = 2,
    Advertising = 3,
    Stopping = 4,
}

#[repr(u8)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum SchedulerActionKind {
    Noop = 0,
    StartAdv = 1,
    StopAdv = 2,
    ResetIdle = 3,
}

#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SchedulerAction {
    pub kind: SchedulerActionKind,
    pub adv_raw: [u8; MAX_BLE_ADV_LEN],
    pub adv_len: u8,
    pub duration_ms: u16,
}

impl SchedulerAction {
    pub const fn noop() -> Self {
        Self {
            kind: SchedulerActionKind::Noop,
            adv_raw: [0u8; MAX_BLE_ADV_LEN],
            adv_len: 0,
            duration_ms: 0,
        }
    }
}

/// Non-blocking `millis()`-driven GAP TX burst state machine (0 heap allocation).
///
/// The active frame is popped from `queue` into `in_flight` during `ConfiguringData`/`Starting`
/// (and retained there across retry), so `queue.push_overwrite` can never overwrite an in-flight
/// frame. `in_flight` is cleared once `on_adv_started` confirms Bluedroid started advertising;
/// transient GAP busy failures retry once before dropping and recording `dropped`.
#[derive(Clone, Debug)]
pub struct TxBurstScheduler<const N: usize = DEFAULT_QUEUE_CAP> {
    pub queue: StaticRingQueue<AdvFrame, N>,
    pub in_flight: Option<AdvFrame>,
    pub phase: BurstPhase,
    pub default_duration_ms: u16,
    pub active_duration_ms: u16,
    pub state_deadline_ms: u32,
    pub watchdog_ms: u32,
    pub retry_count: u8,
}

impl<const N: usize> TxBurstScheduler<N> {
    pub const fn new(default_duration_ms: u16) -> Self {
        Self {
            queue: StaticRingQueue::new(AdvFrame::empty()),
            in_flight: None,
            phase: BurstPhase::Idle,
            default_duration_ms,
            active_duration_ms: default_duration_ms,
            state_deadline_ms: 0,
            watchdog_ms: 300,
            retry_count: 0,
        }
    }

    /// Total frames currently buffered (queued pending frames plus any `in_flight` frame).
    #[inline]
    pub const fn pending_len(&self) -> usize {
        self.queue.len() + if self.in_flight.is_some() { 1 } else { 0 }
    }

    pub fn enqueue(&mut self, frame: AdvFrame) -> bool {
        let reps = frame.repeat.clamp(1, 5);
        let mut clean = true;
        let mut single = frame;
        single.repeat = 1;
        let mut r = 0;
        while r < reps {
            if !self.queue.push_overwrite(single) {
                clean = false;
            }
            r += 1;
        }
        clean
    }

    #[inline]
    fn deadline_reached(now_ms: u32, deadline_ms: u32) -> bool {
        now_ms.wrapping_sub(deadline_ms) < 0x8000_0000
    }

    #[inline]
    fn effective_duration(&self, frame_duration_ms: u16) -> u16 {
        if frame_duration_ms > 0 {
            return frame_duration_ms;
        }
        let base = self.default_duration_ms.clamp(20, 500);
        if self.pending_len() >= ADAPTIVE_BURST_QUEUE_THRESHOLD && base > 60 {
            (base / 2).clamp(55, 70)
        } else {
            base
        }
    }

    pub fn tick(&mut self, now_ms: u32) -> SchedulerAction {
        match self.phase {
            BurstPhase::Idle => self.try_start_next(now_ms),
            BurstPhase::Advertising => {
                if Self::deadline_reached(now_ms, self.state_deadline_ms) {
                    self.phase = BurstPhase::Stopping;
                    self.state_deadline_ms = now_ms.wrapping_add(self.watchdog_ms);
                    let mut act = SchedulerAction::noop();
                    act.kind = SchedulerActionKind::StopAdv;
                    act
                } else {
                    SchedulerAction::noop()
                }
            }
            BurstPhase::Starting => {
                if Self::deadline_reached(now_ms, self.state_deadline_ms) {
                    let _ = self.on_adv_failed();
                    self.phase = BurstPhase::Stopping;
                    self.state_deadline_ms = now_ms.wrapping_add(self.watchdog_ms);
                    let mut act = SchedulerAction::noop();
                    act.kind = SchedulerActionKind::StopAdv;
                    act
                } else {
                    SchedulerAction::noop()
                }
            }
            BurstPhase::ConfiguringData => {
                if Self::deadline_reached(now_ms, self.state_deadline_ms) {
                    let _ = self.on_adv_failed();
                    let mut act = SchedulerAction::noop();
                    act.kind = SchedulerActionKind::ResetIdle;
                    act
                } else {
                    SchedulerAction::noop()
                }
            }
            BurstPhase::Stopping => {
                if Self::deadline_reached(now_ms, self.state_deadline_ms) {
                    self.phase = BurstPhase::Idle;
                    let mut act = SchedulerAction::noop();
                    act.kind = SchedulerActionKind::ResetIdle;
                    act
                } else {
                    SchedulerAction::noop()
                }
            }
        }
    }

    pub fn try_start_next(&mut self, now_ms: u32) -> SchedulerAction {
        if self.phase != BurstPhase::Idle {
            return SchedulerAction::noop();
        }
        let frame = match self.in_flight {
            Some(f) => f,
            None => {
                let Some(f) = self.queue.pop() else {
                    return SchedulerAction::noop();
                };
                self.in_flight = Some(f);
                f
            }
        };
        let mut act = SchedulerAction::noop();
        let Some(adv_len) = frame.to_adv_raw(&mut act.adv_raw) else {
            self.in_flight = None;
            self.queue.record_drop();
            self.retry_count = 0;
            return SchedulerAction::noop();
        };
        let dur = self.effective_duration(frame.duration_ms);
        self.active_duration_ms = dur;
        self.phase = BurstPhase::ConfiguringData;
        self.state_deadline_ms = now_ms.wrapping_add(self.watchdog_ms);
        act.kind = SchedulerActionKind::StartAdv;
        act.adv_len = adv_len;
        act.duration_ms = dur;
        act
    }

    /// Confirm GAP advertising actually started: clear `in_flight` and arm the burst timer.
    pub fn on_adv_started(&mut self, now_ms: u32) {
        if self.phase == BurstPhase::ConfiguringData || self.phase == BurstPhase::Starting {
            self.in_flight = None;
            self.retry_count = 0;
            self.phase = BurstPhase::Advertising;
            self.state_deadline_ms = now_ms.wrapping_add(self.active_duration_ms as u32);
        }
    }

    /// Handle pre-advertising GAP failure (`config_adv_data_raw` or `start_advertising` error).
    /// Returns `true` if `in_flight` was retained for an immediate retry, `false` if dropped.
    pub fn on_adv_failed(&mut self) -> bool {
        self.phase = BurstPhase::Idle;
        if self.in_flight.is_none() {
            self.retry_count = 0;
            return false;
        }
        if self.retry_count < 1 {
            self.retry_count += 1;
            true
        } else {
            self.in_flight = None;
            self.queue.record_drop();
            self.retry_count = 0;
            false
        }
    }

    #[inline]
    pub fn reset_to_idle(&mut self) {
        self.phase = BurstPhase::Idle;
    }

    pub fn on_adv_stopped(&mut self, now_ms: u32) -> SchedulerAction {
        self.phase = BurstPhase::Idle;
        self.try_start_next(now_ms)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_queue_overwrite_confirm_pop_retry_and_adaptive_burst() {
        let mut sched: TxBurstScheduler<4> = TxBurstScheduler::new(120);
        let pdu = [0x67u8; 16];
        for i in 0..5u8 {
            let mut p = pdu;
            p[15] = i;
            // duration_ms=0 triggers adaptive burst compression when queue.len() >= 4
            let frame = AdvFrame::new(&p, 0, 1).unwrap();
            sched.enqueue(frame);
        }
        assert_eq!(sched.queue.len(), 4);
        assert_eq!(sched.queue.dropped_count(), 1);
        assert_eq!(sched.queue.peek().unwrap().pdu[15], 1);

        // With 4 total frames (1 in-flight + 3 queued), default 120ms compresses to 60ms
        let act = sched.tick(1000);
        assert_eq!(act.kind, SchedulerActionKind::StartAdv);
        assert_eq!(act.adv_len, 18);
        assert_eq!(act.adv_raw[0], 17);
        assert_eq!(act.adv_raw[1], AD_TYPE_MESH_MESSAGE);
        assert_eq!(act.duration_ms, 60);
        assert_eq!(sched.queue.len(), 3);
        assert_eq!(sched.pending_len(), 4);
        assert_eq!(sched.in_flight.unwrap().pdu[15], 1);

        // Simulate transient Bluedroid config failure -> in_flight retained for 1 retry
        assert!(sched.on_adv_failed());
        assert_eq!(sched.queue.len(), 3);
        assert_eq!(sched.pending_len(), 4);
        assert_eq!(sched.queue.dropped_count(), 1);

        // Retry succeeds -> on_adv_started clears in_flight (#1), 3 remain queued
        let retry_act = sched.tick(1002);
        assert_eq!(retry_act.kind, SchedulerActionKind::StartAdv);
        assert_eq!(retry_act.adv_raw[17], 1);
        sched.on_adv_started(1005);
        assert!(sched.in_flight.is_none());
        assert_eq!(sched.queue.len(), 3);
        assert_eq!(sched.pending_len(), 3);

        assert_eq!(sched.tick(1050).kind, SchedulerActionKind::Noop);
        assert_eq!(sched.tick(1066).kind, SchedulerActionKind::StopAdv);

        // Next frame (#2): pending_len() is 3 (< 4), so duration restores to full 120ms
        let next = sched.on_adv_stopped(1070);
        assert_eq!(next.kind, SchedulerActionKind::StartAdv);
        assert_eq!(next.adv_raw[17], 2);
        assert_eq!(next.duration_ms, 120);

        // Simulate persistent failure twice -> drops in_flight frame #2 and increments dropped_count
        assert!(sched.on_adv_failed());
        let _ = sched.tick(1072);
        assert!(!sched.on_adv_failed());
        assert!(sched.in_flight.is_none());
        assert_eq!(sched.queue.len(), 2);
        assert_eq!(sched.pending_len(), 2);
        assert_eq!(sched.queue.dropped_count(), 2);
    }

    #[test]
    fn enqueue_overflow_during_in_flight_preserves_in_flight_and_pending_order() {
        let mut sched: TxBurstScheduler<2> = TxBurstScheduler::new(100);
        let mk = |tag: u8| {
            let mut p = [0x11u8; 16];
            p[15] = tag;
            AdvFrame::new(&p, 0, 1).unwrap()
        };
        assert!(sched.enqueue(mk(10)));
        assert!(sched.enqueue(mk(11)));

        // Pop frame 10 into in_flight; queue holds [11]
        let act0 = sched.tick(0);
        assert_eq!(act0.kind, SchedulerActionKind::StartAdv);
        assert_eq!(act0.adv_raw[17], 10);
        assert_eq!(sched.queue.len(), 1);
        assert_eq!(sched.in_flight.unwrap().pdu[15], 10);

        // Overflow pending queue while frame 10 is in flight: 11 overwritten by 12,13 -> queue=[12,13]
        assert!(sched.enqueue(mk(12)));
        assert!(!sched.enqueue(mk(13)));
        assert_eq!(sched.queue.dropped_count(), 1);
        assert_eq!(sched.queue.len(), 2);
        assert_eq!(sched.in_flight.unwrap().pdu[15], 10);

        // Confirm frame 10 started: must NOT pop frame 12 from pending queue
        sched.on_adv_started(5);
        assert!(sched.in_flight.is_none());
        assert_eq!(sched.queue.len(), 2);
        assert_eq!(sched.queue.peek().unwrap().pdu[15], 12);

        // Stop frame 10 -> next started frame must be 12, then 13
        let act1 = sched.on_adv_stopped(110);
        assert_eq!(act1.kind, SchedulerActionKind::StartAdv);
        assert_eq!(act1.adv_raw[17], 12);
        sched.on_adv_started(112);
        let act2 = sched.on_adv_stopped(220);
        assert_eq!(act2.kind, SchedulerActionKind::StartAdv);
        assert_eq!(act2.adv_raw[17], 13);
        sched.on_adv_started(222);
        assert_eq!(sched.queue.len(), 0);
        assert_eq!(sched.queue.dropped_count(), 1);
    }

    #[test]
    fn failed_in_flight_with_full_queue_retries_and_drops_in_flight_only() {
        let mut sched: TxBurstScheduler<2> = TxBurstScheduler::new(100);
        let mk = |tag: u8| {
            let mut p = [0x22u8; 16];
            p[15] = tag;
            AdvFrame::new(&p, 0, 1).unwrap()
        };
        sched.enqueue(mk(1));
        let act = sched.tick(0);
        assert_eq!(act.adv_raw[17], 1);

        // First failure sets retry_count=1 and keeps frame 1 in_flight
        assert!(sched.on_adv_failed());
        assert_eq!(sched.retry_count, 1);

        // Overflow pending queue with 2, 3, 4 (drops pending frame 2, must NOT reset retry_count)
        assert!(sched.enqueue(mk(2)));
        assert!(sched.enqueue(mk(3)));
        assert!(!sched.enqueue(mk(4)));
        assert_eq!(sched.queue.dropped_count(), 1);
        assert_eq!(sched.retry_count, 1);
        assert_eq!(sched.in_flight.unwrap().pdu[15], 1);

        // Retry still sends frame 1; second failure drops ONLY frame 1, leaving [3, 4]
        let retry = sched.tick(10);
        assert_eq!(retry.adv_raw[17], 1);
        assert!(!sched.on_adv_failed());
        assert!(sched.in_flight.is_none());
        assert_eq!(sched.queue.dropped_count(), 2);
        assert_eq!(sched.queue.len(), 2);
        assert_eq!(sched.queue.peek().unwrap().pdu[15], 3);
    }
}
