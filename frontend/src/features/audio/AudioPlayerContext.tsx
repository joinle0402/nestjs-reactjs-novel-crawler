import { createContext, useContext, useEffect, useEffectEvent, useRef, useState, type ReactNode } from 'react';
import {
    getChapter,
    getChapterAudioUrl,
    getChapterByNumber,
    getChapterLiveAudioUrl,
    type ChapterDetail,
    type ChapterNeighbor,
} from '@/features/chapters/api/chaptersApi.ts';
import { getBgmAudioUrl } from '@/features/bgm/api/bgmApi.ts';
import { getPlayback, upsertPlayback } from '@/features/novels/api/novelsApi.ts';

export type PlayerStatus = 'idle' | 'loading' | 'playing' | 'paused' | 'error';

export type PlayableTrack = {
    novelId: number;
    novelTitle: string;
    chapterId: number;
    chapterNumber: number;
    chapterTitle: string;
    prev: ChapterNeighbor | null;
    next: ChapterNeighbor | null;
    hasBgm: boolean;
};

type AudioPlayerContextValue = {
    track: PlayableTrack | null;
    status: PlayerStatus;
    currentTime: number;
    duration: number;
    rate: number;
    bgmId: string | null;
    bgmAlways: boolean;
    effectiveBgmId: string | null;
    errorMessage: string | null;
    playChapter: (input: {
        novelId: number;
        novelTitle: string;
        chapterId: number;
        resumePositionSec?: number;
    }) => Promise<void>;
    resumeNovel: (novelId: number, novelTitle: string) => Promise<PlayableTrack | null>;
    togglePlay: () => void;
    pause: () => void;
    seek: (seconds: number) => void;
    seekBy: (deltaSeconds: number) => void;
    setRate: (rate: number) => void;
    setBgmId: (id: string | null) => void;
    setBgmAlwaysOn: (id: string | null) => void;
    selectDefaultBgm: (ids: string[], chapterHasBgm?: boolean) => void;
    playPrev: () => Promise<void>;
    playNext: () => Promise<void>;
    stop: () => void;
};

const AudioPlayerContext = createContext<AudioPlayerContextValue | null>(null);

const PLAYBACK_SAVE_INTERVAL_MS = 8_000;
const LIVE_SWITCH_POLL_MS = 2_000;
const RATES = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;
const BGM_STORAGE_KEY = 'nc-bgm-id';
const BGM_ALWAYS_STORAGE_KEY = 'nc-bgm-always';
const BGM_OFF = 'off';
const BGM_VOLUME = 0.13;

function readStoredBgm(): { id: string | null; explicitOff: boolean } {
    try {
        const value = localStorage.getItem(BGM_STORAGE_KEY);
        if (value == null) {
            return { id: null, explicitOff: false };
        }
        const trimmed = value.trim();
        if (!trimmed || trimmed === BGM_OFF) {
            return { id: null, explicitOff: true };
        }
        return { id: trimmed, explicitOff: false };
    } catch {
        return { id: null, explicitOff: false };
    }
}

function readStoredBgmAlways(id: string | null): boolean {
    try {
        return id != null && localStorage.getItem(BGM_ALWAYS_STORAGE_KEY) === '1';
    } catch {
        return false;
    }
}

function toTrack(novelTitle: string, chapter: ChapterDetail): PlayableTrack {
    return {
        novelId: chapter.novelId,
        novelTitle,
        chapterId: chapter.id,
        chapterNumber: chapter.chapterNumber,
        chapterTitle: chapter.title,
        prev: chapter.prev,
        next: chapter.next,
        hasBgm: chapter.hasBgm,
    };
}

function hasPlayableAudio(chapter: Pick<ChapterDetail | ChapterNeighbor, 'hasMp3' | 'hasPartialMp3'>): boolean {
    return chapter.hasMp3 || chapter.hasPartialMp3;
}

async function findNearestWithAudio(
    start: ChapterNeighbor | null,
    direction: 'prev' | 'next',
    depth = 0,
): Promise<ChapterDetail | null> {
    if (!start || depth > 30) {
        return null;
    }
    const detail = await getChapter(start.id);
    if (hasPlayableAudio(detail)) {
        return detail;
    }
    const neighbor = direction === 'prev' ? detail.prev : detail.next;
    return findNearestWithAudio(neighbor, direction, depth + 1);
}

export function AudioPlayerProvider({ children }: { children: ReactNode }) {
    const audioRef = useRef<HTMLAudioElement | null>(null);
    const bgmRef = useRef<HTMLAudioElement | null>(null);
    const trackRef = useRef<PlayableTrack | null>(null);
    const rateRef = useRef(1.5);
    const storedBgm = readStoredBgm();
    const storedBgmAlways = readStoredBgmAlways(storedBgm.id);
    const bgmIdRef = useRef<string | null>(storedBgm.id);
    const bgmAlwaysRef = useRef(storedBgmAlways);
    const explicitOffRef = useRef(storedBgm.explicitOff);
    const bgmOverrideRef = useRef<string | null | undefined>(undefined);
    const lastSavedAtRef = useRef(0);
    const pendingResumeRef = useRef<number | null>(null);
    const switchingToFinalRef = useRef(false);
    const resumeInflightRef = useRef<{ novelId: number; promise: Promise<PlayableTrack | null> } | null>(null);
    const syncBgmRef = useRef<(playing: boolean) => void>(() => undefined);

    const [track, setTrack] = useState<PlayableTrack | null>(null);
    const [liveTrackId, setLiveTrackId] = useState<number | null>(null);
    const [status, setStatus] = useState<PlayerStatus>('idle');
    const [currentTime, setCurrentTime] = useState(0);
    const [duration, setDuration] = useState(0);
    const [rate, setRateState] = useState(1.5);
    const [bgmId, setBgmIdState] = useState<string | null>(bgmIdRef.current);
    const [bgmAlways, setBgmAlwaysState] = useState(storedBgmAlways);
    const [bgmOverride, setBgmOverrideState] = useState<string | null | undefined>(undefined);
    const [errorMessage, setErrorMessage] = useState<string | null>(null);

    useEffect(() => {
        trackRef.current = track;
    }, [track]);

    useEffect(() => {
        rateRef.current = rate;
        const audio = audioRef.current;
        if (audio) {
            audio.playbackRate = rate;
        }
    }, [rate]);

    useEffect(() => {
        const audio = new Audio();
        audio.preload = 'metadata';
        audio.playbackRate = rateRef.current;
        audioRef.current = audio;

        const onLoaded = () => {
            switchingToFinalRef.current = false;
            // Changing src / load() resets playbackRate to 1 — re-apply UI rate.
            audio.playbackRate = rateRef.current;
            setDuration(Number.isFinite(audio.duration) ? audio.duration : 0);
            const resumeAt = pendingResumeRef.current;
            if (resumeAt != null && resumeAt > 0 && resumeAt < audio.duration) {
                audio.currentTime = resumeAt;
                setCurrentTime(resumeAt);
            }
            pendingResumeRef.current = null;
        };
        const onDurationChange = () => {
            if (Number.isFinite(audio.duration)) {
                setDuration(audio.duration);
            }
        };
        const onTimeUpdate = () => setCurrentTime(audio.currentTime);
        const onPlay = () => {
            setStatus('playing');
            syncBgmRef.current(true);
        };
        const onPause = () => {
            if (switchingToFinalRef.current) {
                return;
            }
            if (!audio.ended) {
                setStatus('paused');
                syncBgmRef.current(false);
            }
        };
        const onWaiting = () => setStatus('loading');
        const onPlaying = () => setStatus('playing');
        const onError = () => {
            switchingToFinalRef.current = false;
            setStatus('error');
            setErrorMessage('Không phát được file MP3. Kiểm tra backend / STORAGE_ROOT.');
        };

        audio.addEventListener('loadedmetadata', onLoaded);
        audio.addEventListener('durationchange', onDurationChange);
        audio.addEventListener('timeupdate', onTimeUpdate);
        audio.addEventListener('play', onPlay);
        audio.addEventListener('pause', onPause);
        audio.addEventListener('waiting', onWaiting);
        audio.addEventListener('playing', onPlaying);
        audio.addEventListener('error', onError);

        return () => {
            audio.pause();
            audio.removeAttribute('src');
            audio.load();
            audio.removeEventListener('loadedmetadata', onLoaded);
            audio.removeEventListener('durationchange', onDurationChange);
            audio.removeEventListener('timeupdate', onTimeUpdate);
            audio.removeEventListener('play', onPlay);
            audio.removeEventListener('pause', onPause);
            audio.removeEventListener('waiting', onWaiting);
            audio.removeEventListener('playing', onPlaying);
            audio.removeEventListener('error', onError);
            audioRef.current = null;
        };
    }, []);

    useEffect(() => {
        const bgm = new Audio();
        bgm.loop = true;
        bgm.preload = 'none';
        bgm.volume = BGM_VOLUME;
        bgmRef.current = bgm;
        return () => {
            bgm.pause();
            bgm.removeAttribute('src');
            bgmRef.current = null;
        };
    }, []);

    // Nhạc nền luôn bật: trình duyệt chặn autoplay sau khi tải lại trang → thử phát lại ở tương tác đầu tiên.
    useEffect(() => {
        if (!bgmAlways) {
            return;
        }
        const resume = () => syncBgmRef.current(true);
        window.addEventListener('pointerdown', resume);
        window.addEventListener('keydown', resume);
        return () => {
            window.removeEventListener('pointerdown', resume);
            window.removeEventListener('keydown', resume);
        };
    }, [bgmAlways]);

    const syncBgm = (voicePlaying: boolean) => {
        const bgm = bgmRef.current;
        if (!bgm) {
            return;
        }
        const alwaysOn = bgmAlwaysRef.current;
        const id = alwaysOn
            ? bgmIdRef.current
            : bgmOverrideRef.current !== undefined
              ? bgmOverrideRef.current
              : bgmIdRef.current;
        if (!id) {
            bgm.pause();
            if (bgm.dataset.track) {
                delete bgm.dataset.track;
                bgm.removeAttribute('src');
                bgm.load();
            }
            return;
        }
        if (bgm.dataset.track !== id) {
            bgm.dataset.track = id;
            bgm.src = getBgmAudioUrl(id);
            bgm.loop = true;
            bgm.volume = BGM_VOLUME;
            bgm.load();
        }
        if (voicePlaying || alwaysOn) {
            if (bgm.paused) {
                void bgm.play().catch(() => undefined);
            }
            return;
        }
        bgm.pause();
    };
    syncBgmRef.current = syncBgm;

    const savePlayback = useEffectEvent(async (force = false) => {
        const current = trackRef.current;
        const audio = audioRef.current;
        if (!current || !audio) {
            return;
        }
        const now = Date.now();
        if (!force && now - lastSavedAtRef.current < PLAYBACK_SAVE_INTERVAL_MS) {
            return;
        }
        lastSavedAtRef.current = now;
        try {
            await upsertPlayback(current.novelId, {
                chapterNumber: current.chapterNumber,
                positionSec: Math.max(0, audio.currentTime || 0),
            });
        } catch {
            // ignore transient save errors
        }
    });

    const loadAndPlay = useEffectEvent(async (novelTitle: string, chapter: ChapterDetail, resumePositionSec?: number) => {
        const audio = audioRef.current;
        if (!audio) {
            return;
        }
        if (!hasPlayableAudio(chapter)) {
            setStatus('error');
            setErrorMessage('Chương này chưa có MP3.');
            return;
        }

        await savePlayback(true);

        const nextTrack = toTrack(novelTitle, chapter);
        setTrack(nextTrack);
        setErrorMessage(null);
        setStatus('loading');
        setCurrentTime(resumePositionSec ?? 0);
        setDuration(0);
        pendingResumeRef.current = resumePositionSec ?? null;
        lastSavedAtRef.current = 0;

        audio.src = chapter.hasMp3 ? getChapterAudioUrl(chapter.id) : getChapterLiveAudioUrl(chapter.id);
        setLiveTrackId(chapter.hasMp3 ? null : chapter.id);
        audio.load();
        // load() resets playbackRate; set again before play and again on loadedmetadata.
        audio.playbackRate = rateRef.current;
        try {
            await audio.play();
            audio.playbackRate = rateRef.current;
            setStatus('playing');
        } catch {
            setStatus('paused');
        }
    });

    useEffect(() => {
        const audio = audioRef.current;
        if (!audio) {
            return;
        }

        const onEnded = () => {
            void (async () => {
                await savePlayback(true);
                const current = trackRef.current;
                if (!current?.next) {
                    setStatus('paused');
                    syncBgmRef.current(false);
                    return;
                }
                try {
                    const nextChapter = hasPlayableAudio(current.next)
                        ? await getChapter(current.next.id)
                        : await findNearestWithAudio(current.next, 'next');
                    if (!nextChapter) {
                        setStatus('paused');
                        syncBgmRef.current(false);
                        return;
                    }
                    await loadAndPlay(current.novelTitle, nextChapter, 0);
                } catch {
                    setStatus('error');
                    setErrorMessage('Không tải được chương tiếp theo.');
                    syncBgmRef.current(false);
                }
            })();
        };

        audio.addEventListener('ended', onEnded);
        return () => audio.removeEventListener('ended', onEnded);
    }, [loadAndPlay, savePlayback]);

    // Đang phát bản partial: khi worker hoàn tất, chuyển sang file final (có Range/seek)
    // và giữ nguyên vị trí đang nghe.
    useEffect(() => {
        if (liveTrackId == null) {
            return;
        }
        let cancelled = false;
        const timer = window.setInterval(() => {
            void (async () => {
                try {
                    const latest = await getChapter(liveTrackId);
                    if (cancelled) {
                        return;
                    }
                    const current = trackRef.current;
                    const audio = audioRef.current;
                    if (!current || current.chapterId !== liveTrackId || !audio) {
                        return;
                    }
                    if (latest.hasMp3) {
                        setLiveTrackId(null);
                        const resumeAt = audio.currentTime || 0;
                        const wasPlaying = !audio.paused && !audio.ended;
                        if (latest.hasBgm !== current.hasBgm) {
                            setTrack((prev) =>
                                prev && prev.chapterId === latest.id ? { ...prev, hasBgm: latest.hasBgm } : prev,
                            );
                        }
                        pendingResumeRef.current = resumeAt > 0 ? resumeAt : null;
                        switchingToFinalRef.current = true;
                        audio.src = `${getChapterAudioUrl(latest.id)}?v=${Date.now()}`;
                        audio.load();
                        audio.playbackRate = rateRef.current;
                        if (wasPlaying) {
                            try {
                                await audio.play();
                            } catch {
                                switchingToFinalRef.current = false;
                                setStatus('paused');
                            }
                        } else {
                            switchingToFinalRef.current = false;
                            setCurrentTime(resumeAt);
                            setDuration(Number.isFinite(audio.duration) ? audio.duration : 0);
                            setStatus('paused');
                        }
                    } else if (!latest.hasPartialMp3) {
                        setLiveTrackId(null);
                    }
                } catch {
                    // Lỗi mạng tạm thời: thử lại ở nhịp poll sau.
                }
            })();
        }, LIVE_SWITCH_POLL_MS);
        return () => {
            cancelled = true;
            window.clearInterval(timer);
        };
    }, [liveTrackId]);

    useEffect(() => {
        const audio = audioRef.current;
        if (!audio) {
            return;
        }
        const onTimeUpdateSave = () => {
            void savePlayback(false);
        };
        audio.addEventListener('timeupdate', onTimeUpdateSave);
        return () => audio.removeEventListener('timeupdate', onTimeUpdateSave);
    }, [savePlayback]);

    useEffect(() => {
        const onUnload = () => {
            void savePlayback(true);
        };
        window.addEventListener('beforeunload', onUnload);
        return () => window.removeEventListener('beforeunload', onUnload);
    }, [savePlayback]);

    const playChapter: AudioPlayerContextValue['playChapter'] = async ({ novelId, novelTitle, chapterId, resumePositionSec }) => {
        setStatus('loading');
        setErrorMessage(null);
        try {
            const chapter = await getChapter(chapterId);
            if (chapter.novelId !== novelId) {
                throw new Error('Chapter không thuộc truyện này');
            }
            await loadAndPlay(novelTitle, chapter, resumePositionSec);
        } catch {
            setStatus('error');
            setErrorMessage('Không tải được chương để nghe.');
        }
    };

    const resumeNovel: AudioPlayerContextValue['resumeNovel'] = async (novelId, novelTitle) => {
        const inflight = resumeInflightRef.current;
        if (inflight?.novelId === novelId) {
            return inflight.promise;
        }

        const promise = (async (): Promise<PlayableTrack | null> => {
            try {
                const current = trackRef.current;
                if (current?.novelId === novelId) {
                    return current;
                }
                const playback = await getPlayback(novelId);
                if (!playback) {
                    return null;
                }
                const stillCurrent = trackRef.current;
                if (stillCurrent?.novelId === novelId && stillCurrent.chapterNumber === playback.chapterNumber) {
                    return stillCurrent;
                }
                const chapter = await getChapterByNumber(novelId, playback.chapterNumber);
                await loadAndPlay(novelTitle, chapter, playback.positionSec);
                return toTrack(novelTitle, chapter);
            } catch {
                setStatus('error');
                setErrorMessage('Không tiếp tục nghe được từ vị trí đã lưu.');
                return null;
            }
        })();

        resumeInflightRef.current = { novelId, promise };
        try {
            return await promise;
        } finally {
            if (resumeInflightRef.current?.promise === promise) {
                resumeInflightRef.current = null;
            }
        }
    };

    const togglePlay = () => {
        const audio = audioRef.current;
        if (!audio || !track) {
            return;
        }
        if (audio.paused) {
            void audio.play().then(() => setStatus('playing')).catch(() => setStatus('paused'));
        } else {
            audio.pause();
            void savePlayback(true);
            setStatus('paused');
        }
    };

    const pause = () => {
        audioRef.current?.pause();
        void savePlayback(true);
        setStatus('paused');
    };

    const seek = (seconds: number) => {
        const audio = audioRef.current;
        if (!audio || !Number.isFinite(seconds)) {
            return;
        }
        audio.currentTime = Math.max(0, Math.min(seconds, audio.duration || seconds));
        setCurrentTime(audio.currentTime);
        void savePlayback(true);
    };

    const seekBy = (deltaSeconds: number) => {
        const audio = audioRef.current;
        if (!audio || !Number.isFinite(deltaSeconds)) {
            return;
        }
        seek((audio.currentTime || 0) + deltaSeconds);
    };

    const setRate = (nextRate: number) => {
        rateRef.current = nextRate;
        setRateState(nextRate);
        const audio = audioRef.current;
        if (audio) {
            audio.playbackRate = nextRate;
        }
    };

    const persistBgmAlways = (enabled: boolean) => {
        bgmAlwaysRef.current = enabled;
        setBgmAlwaysState(enabled);
        try {
            localStorage.setItem(BGM_ALWAYS_STORAGE_KEY, enabled ? '1' : '0');
        } catch {
            // ignore storage failures
        }
    };

    const setBgmId = (id: string | null) => {
        const next = id && id.trim() ? id : null;
        bgmOverrideRef.current = undefined;
        setBgmOverrideState(undefined);
        explicitOffRef.current = !next;
        bgmIdRef.current = next;
        setBgmIdState(next);
        if (!next) {
            // Tắt nhạc nền cũng tắt chế độ nghe nền liên tục.
            persistBgmAlways(false);
        }
        try {
            localStorage.setItem(BGM_STORAGE_KEY, next ?? BGM_OFF);
        } catch {
            // ignore storage failures
        }
        const bgm = bgmRef.current;
        if (bgm && bgm.dataset.track !== (next ?? '')) {
            delete bgm.dataset.track;
        }
        const voice = audioRef.current;
        const playing = Boolean(voice && trackRef.current && !voice.paused && !voice.ended);
        syncBgm(playing);
    };

    const setBgmAlwaysOn = (id: string | null) => {
        const next = id && id.trim() ? id : null;
        persistBgmAlways(next != null);
        setBgmId(next);
    };

    const selectDefaultBgm = (ids: string[], chapterHasBgm = false) => {
        const applyOverride = (value: string | null | undefined) => {
            if (bgmOverrideRef.current === value) {
                return;
            }
            bgmOverrideRef.current = value;
            setBgmOverrideState(value);
        };
        const resync = () => {
            const voice = audioRef.current;
            const playing = Boolean(voice && trackRef.current && !voice.paused && !voice.ended);
            syncBgm(playing);
        };

        if (bgmAlwaysRef.current) {
            // Người dùng đã bật nhạc nền liên tục: bỏ qua nhạc nền theo chương.
            applyOverride(undefined);
            resync();
            return;
        }
        if (chapterHasBgm) {
            // MP3 đã trộn nhạc nền: mặc định tắt nhạc nền cho chương này (không ghi đè lựa chọn của người dùng).
            applyOverride(null);
            resync();
            return;
        }
        applyOverride(undefined);
        if (explicitOffRef.current) {
            resync();
            return;
        }
        const current = bgmIdRef.current;
        if (current && ids.includes(current)) {
            resync();
            return;
        }
        const first = ids.find((id) => id.trim()) ?? null;
        if (!first) {
            resync();
            return;
        }
        setBgmId(first);
    };

    const playPrev = async () => {
        const current = trackRef.current;
        if (!current?.prev) {
            return;
        }
        try {
            const prevChapter = hasPlayableAudio(current.prev)
                ? await getChapter(current.prev.id)
                : await findNearestWithAudio(current.prev, 'prev');
            if (!prevChapter) return;
            await loadAndPlay(current.novelTitle, prevChapter, 0);
        } catch {
            setStatus('error');
            setErrorMessage('Không tải được chương trước.');
        }
    };

    const playNext = async () => {
        const current = trackRef.current;
        if (!current?.next) {
            return;
        }
        try {
            const nextChapter = hasPlayableAudio(current.next)
                ? await getChapter(current.next.id)
                : await findNearestWithAudio(current.next, 'next');
            if (!nextChapter) return;
            await loadAndPlay(current.novelTitle, nextChapter, 0);
        } catch {
            setStatus('error');
            setErrorMessage('Không tải được chương tiếp theo.');
        }
    };

    const stop = () => {
        const audio = audioRef.current;
        void savePlayback(true);
        if (audio) {
            audio.pause();
            audio.removeAttribute('src');
            audio.load();
        }
        setTrack(null);
        setLiveTrackId(null);
        setStatus('idle');
        setCurrentTime(0);
        setDuration(0);
        setErrorMessage(null);
    };

    const value: AudioPlayerContextValue = {
        track,
        status,
        currentTime,
        duration,
        rate,
        bgmId,
        bgmAlways,
        effectiveBgmId: bgmOverride !== undefined ? bgmOverride : bgmId,
        errorMessage,
        playChapter,
        resumeNovel,
        togglePlay,
        pause,
        seek,
        seekBy,
        setRate,
        setBgmId,
        setBgmAlwaysOn,
        selectDefaultBgm,
        playPrev,
        playNext,
        stop,
    };

    return <AudioPlayerContext.Provider value={value}>{children}</AudioPlayerContext.Provider>;
}

export function useAudioPlayer() {
    const ctx = useContext(AudioPlayerContext);
    if (!ctx) {
        throw new Error('useAudioPlayer must be used within AudioPlayerProvider');
    }
    return ctx;
}

export { RATES };
