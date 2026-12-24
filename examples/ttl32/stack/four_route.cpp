// Two routing faces of a four-layer, 100 mm TTL32 board. VCC and GND
// have dedicated inner planes. A path may be displaced, never silently skipped.
#include <algorithm>
#include <array>
#include <climits>
#include <cmath>
#include <iostream>
#include <map>
#include <numeric>
#include <queue>
#include <random>
#include <sstream>
#include <string>
#include <vector>
using namespace std;
#ifndef STEP
#define STEP 166666
#endif
constexpr int G = STEP, N = 100000000 / G + 1, M = N * N, Inf = 1000000000, SIG = 0, PWR = 1,
              VIA = 2;
// Units are integer nanometres, including trace radii and the plated via pad.
constexpr int rad[] = {87500, 125000, 225000};
constexpr int clearance = 150000;
static_assert(G >= 100000 && G <= 175000, "unsupported search grid");

int X(int u) { return u % N; }
int Y(int u) { return u / N % N; }
int Z(int u) { return u / M; }
int other(int u) { return u < M ? u + M : u - M; }
int ds[] = {1, N + 1, N, N - 1, -1, -1 - N, -N, 1 - N};
long long sq(long long x) { return x * x; }
int octile(int a, int b) {
    int dx = abs(X(a) - X(b)), dy = abs(Y(a) - Y(b));
    return 10 * max(dx, dy) + 4 * min(dx, dy);
}
int base = 42000;
struct Pin {
    int u;
    bool thru;
    string name;
};
struct Job {
    int n, k;
    vector<Pin> pins;
    vector<vector<int>> paths;
    vector<int> holes;
    bool dirty = true;
    int score = 0;
    int failures = 0;
};
vector<Job> jobs;
map<int, string> nets;
struct Cell {
    int block[3] = {}, occ[3] = {}, hist[3] = {};
    int tag = 0, cost = 0, prev = -1, drill = -1;
    int target = 0, reserve = 0;
    short diag[2][4] = {};
};
vector<Cell> board(2 * M);
void block(int &a, int net) { a = !a ? net : a == net ? a : -1; }
void static_mask(int x, int y, int z, int w, int h, int n, bool hole, bool line) {
    int radius = line ? 87500 : 0;
    for (int j = max(0, (y - h - 540000) / G); j <= min(N - 1, (y + h + 540000) / G); j++)
        for (int i = max(0, (x - w - 540000) / G); i <= min(N - 1, (x + w + 540000) / G); i++) {
            int dx = max(0, abs(G * i - x) - w), dy = max(0, abs(G * j - y) - h);
            long long d = sq(dx) + sq(dy);
            auto &c = board[i + j * N + z * M];
            for (int k = 0; k <= 2; k++) {
                int margin = clearance + 500;
                if (line)
                    margin += 2500;
                int r = rad[k] + margin + radius;
                if (d < sq(r))
                    block(c.block[k], k == VIA && (hole || d < sq(251000)) ? -1 : n);
                // Test the swept diagonal against rounded rectangle corners. A legal
                // centre at each end doesn't by itself guarantee edge clearance.
                if (k == VIA || d < sq(r) || d > sq(r) + 2 * sq(G))
                    continue;
                int qx = x + (i * G < x ? -w : w) - i * G, qy = y + (j * G < y ? -h : h) - j * G;
                for (int a = 0; a < 4; a++) {
                    int sx = (a == 0 || a == 3) ? 1 : -1, sy = a < 2 ? 1 : -1;
                    int along = sx * qx + sy * qy;
                    if (along > 0 && along < 2 * G && sq(sx * qy - sy * qx) < 2 * sq(r)) {
                        auto &entry = c.diag[k][a];
                        entry = (!entry || entry == n) ? n : -1;
                    }
                }
            }
        }
}
// Two pads already joined by a fixed trace form a completed job. Do not infer
// that a net is wired from its name, or discard the remaining pins of a fanout.
struct Land {
    int x, y, z, w, h;
    bool contains(int a, int b, int side) const {
        return (z == 2 || side == z) && abs(a - x) <= w / 2 && abs(b - y) <= h / 2;
    }
};
struct Segment {
    int x, y, z, u, v;
    bool spans(const Land &a, const Land &b) const {
        return a.contains(x, y, z) && b.contains(u, v, z);
    }
};
bool input() {
    int n, x, y, z, w, h;
    string kind, name, tag;
    map<int, vector<Pin>> group;
    map<int, vector<Land>> lands;
    map<int, vector<Segment>> fixed;
    string row;
    while (getline(cin, row)) {
        if (row.empty())
            continue;
        istringstream fields(row);
        string excess;
        if (!(fields >> kind >> n >> name >> tag >> x >> y >> z >> w >> h) || fields >> excess)
            return false;
        if (n > SHRT_MAX || n < -1 || n == 0 || z < 0 || z > 2 || x < 0 || x > 100000000 || y < 0 ||
            y > 100000000 || w < 0 || h < 0 || w > 100000000 || h > 100000000)
            return false;
        if (n > 0 && nets.count(n) && nets.at(n) != name)
            return false;
        if (kind == "pad" && (!w || !h))
            return false;
        if (kind == "line" && (n < 1 || z == 2))
            return false;
        if (kind == "pad" && n > 0)
            lands[n].push_back({x, y, z, w, h});
        if (kind == "line")
            fixed[n].push_back({x, y, z, w, h});
        nets[n] = name;
        x -= base;
        y -= base;
        if (kind == "line") {
            w -= base;
            h -= base;
        }
        if (kind != "pad" && kind != "line")
            return false;
        for (int side : {0, 1})
            if (z == 2 || side == z) {
                if (kind == "pad")
                    static_mask(x, y, side, w / 2, h / 2, n, z == 2, false);
                else {
                    int m = 1 + max(abs(x - w), abs(y - h)) / 40000;
                    for (int i = 0; i <= m; i++)
                        static_mask(x + (long long)(w - x) * i / m, y + (long long)(h - y) * i / m,
                                    side, 0, 0, n, false, true);
                }
            }
        if (kind == "pad" && n > 0) {
            int u = (x + G / 2) / G + N * ((y + G / 2) / G) + (z == 1 ? M : 0);
            if (u < 0 || u >= 2 * M || min({X(u), Y(u), N - 1 - X(u), N - 1 - Y(u)}) < 1)
                return false;
            group[n].push_back({u, z == 2, tag});
        }
    }
    for (int u = 0; u < 2 * M; u++) {
        int e = min({X(u) * G + base, Y(u) * G + base, 100000000 - X(u) * G - base,
                     100000000 - Y(u) * G - base});
        for (int k = 0; k < 3; k++)
            if (e < 300000 + rad[k])
                board[u].block[k] = -1;
    }
    for (auto &[id, list] : group) {
        if (nets[id] == "VCC" || nets[id] == "GND") {
            for (auto p : list)
                if (!p.thru)
                    jobs.push_back({id, PWR, {p}, {}, {}});
        } else if (list.size() > 1) {
            if (list.size() == 2 && fixed.count(id)) {
                const auto &a = lands[id][0], &b = lands[id][1];
                if (any_of(fixed[id].begin(), fixed[id].end(),
                           [&](auto &line) { return line.spans(a, b) || line.spans(b, a); }))
                    continue;
            }
            jobs.push_back({id, SIG, list, {}, {}});
            for (auto p : list)
                jobs.back().score = max(jobs.back().score, octile(list[0].u, p.u));
        }
    }
    return cin.eof() && !group.empty();
}
struct Offset {
    int d;
    array<int, 3> mask;
};
vector<Offset> stencil[3];
void setup() {
    for (int k = 0; k < 3; k++) {
        int r = (rad[k] + 375000 + G - 1) / G;
        for (int y = -r; y <= r; y++)
            for (int x = -r; x <= r; x++) {
                Offset o{x + y * N, {}};
                for (int t = 0; t < 3; t++) {
                    int extra =
                        (x && y && !(k == VIA && t == VIA)) ? (G <= 110000 ? 8000 : 15000) : 0;
                    o.mask[t] = (sq(x) + sq(y)) * sq(G) < sq(rad[k] + rad[t] + clearance + extra);
                }
                if (o.mask[VIA])
                    stencil[k].push_back(o);
            }
    }
}
void mark(int u, int k, int dir) {
    for (auto &o : stencil[k]) {
        int i = u + o.d;
        if (i < 0 || i >= 2 * M)
            continue;
        auto &c = board[i];
        for (int t = 0; t < 3; t++)
            c.occ[t] += o.mask[t] * dir;
    }
}
void paint(Job &j, int dir) {
    for (auto &p : j.paths)
        for (int u : p)
            mark(u, j.k, dir);
    for (int u : j.holes) {
        mark(u, VIA, dir);
        mark(other(u), VIA, dir);
    }
}
int stamp = 0, nettag = 0, price = 0, viaPrice = 0, weight = 0, roundno = 0;
long long visited = 0;
struct Step {
    int f, g, u;
    bool operator<(const Step &b) const {
        return f != b.f ? f > b.f : g != b.g ? g < b.g : u > b.u;
    }
};
vector<Step> heap;
int findpath(Job &j, const Pin &p, int goal, bool full) {
    int n = j.n, k = j.k;
    bool power = k == PWR;
    ++stamp;
    heap.clear();
    int best = Inf, last = -1;
    auto push = [&](int u, int g, int from, int via) {
        Cell &c = board[u];
        if (c.tag == stamp && g >= c.cost)
            return;
        c.prev = from;
        c.tag = stamp;
        c.cost = g;
        c.drill = via;
        int f =
            g + (power ? 0 : octile(u, goal) * weight / 10 + (Z(u) != Z(goal) ? viaPrice / 2 : 0));
        if (c.target == nettag && !power)
            f = g;
        heap.push_back({f, g, u});
        push_heap(heap.begin(), heap.end());
    };
    push(p.u, 0, -1, -1);
    if (p.thru)
        push(other(p.u), 0, -1, -1);
    // A bounded local search is retried over both complete routing faces.
    int budget = full ? M * 6 : (power ? 8000 : 32000);
    while (!heap.empty()) {
        pop_heap(heap.begin(), heap.end());
        auto top = heap.back();
        heap.pop_back();
        auto [f, g, u] = top;
        Cell &c = board[u];
        if (g != c.cost)
            continue;
        if (g >= best || --budget <= 0)
            break;
        ++visited;
        if (!power && c.target == nettag) {
            last = u;
            break;
        }
        int prev = c.prev < 0 ? 0 : u - c.prev;
        for (int a = 0; a < 8; a++) {
            int v = u + ds[a];
            auto &b = board[v];
            if (a & 1) {
                int d = c.diag[k][a / 2], e = b.diag[k][(a / 2 + 2) % 4];
                if ((d && d != n) || (e && e != n))
                    continue;
            }
            if (b.block[k] && b.block[k] != n)
                continue;
            int bend = (!prev || abs(prev) == M || prev == ds[a])
                           ? 0
                           : (prev == ds[(a + 1) % 8] || prev == ds[(a + 7) % 8] ? 9 : 46);
            int ng = g + (a % 2 ? 14 : 10) + bend + b.hist[k] + (b.occ[k] ? price : 0);
            if (ng < best)
                push(v, ng, u, c.drill);
        }
        if (abs(prev) == M || c.reserve == nettag)
            continue;
        if (c.block[VIA] && c.block[VIA] != n)
            continue;
        int v = other(u);
        auto &b = board[v];
        if (b.block[VIA] && b.block[VIA] != n)
            continue;
        if (c.drill >= 0 &&
            sq(X(u) - X(c.drill)) * sq(G) + sq(Y(u) - Y(c.drill)) * sq(G) < sq(680000))
            continue;
        int span = c.hist[VIA] + b.hist[VIA] + ((c.occ[VIA] || b.occ[VIA]) ? price * 5 : 0);
        if (power) {
            if (g + span < best) {
                best = g + span;
                last = u;
            }
        } else
            push(v, g + viaPrice + span, u, u);
    }
    return last;
}
void addVia(Job &j, int u) {
    j.holes.push_back(u);
    for (int side : {u, other(u)})
        for (auto &o : stencil[VIA])
            if (o.mask[VIA]) {
                int v = side + o.d;
                if (v >= 0 && v < 2 * M)
                    board[v].reserve = nettag;
            }
}
bool route(Job &j, mt19937 &gen) {
    ++nettag;
    j.paths.clear();
    j.holes.clear();
    int count = j.pins.size();
    vector<bool> done(count);
    int root = j.failures ? gen() % count : 0;
    vector<int> near(count, Inf), target(count, -1);
    auto commit = [&](int i) {
        done[i] = true;
        auto &pin = j.pins[i];
        board[pin.u].target = nettag;
        if (pin.thru)
            board[other(pin.u)].target = nettag;
        for (int a = 0; a < count; a++)
            if (!done[a]) {
                int d = octile(j.pins[a].u, pin.u);
                if (d < near[a]) {
                    near[a] = d;
                    target[a] = pin.u;
                }
            }
    };
    if (j.k == SIG)
        commit(root);
    for (int h = (j.k == SIG); h < count; h++) {
        int close = -1;
        for (int i = 0; i < count; i++)
            if (!done[i] && (close < 0 || near[i] < near[close]))
                close = i;
        int end = findpath(j, j.pins[close], target[close], false);
        if (end < 0)
            end = findpath(j, j.pins[close], target[close], true);
        if (end < 0) {
            cerr << "isolated " << j.pins[close].name << " " << nets[j.n] << "\n";
            return false;
        }
        if (j.k == PWR)
            addVia(j, end);
        vector<int> path;
        for (int u = end; u >= 0; u = board[u].prev) {
            path.push_back(u);
            board[u].target = nettag;
            if (board[u].prev != -1 && Z(u) != Z(board[u].prev))
                addVia(j, u);
        }
        j.paths.push_back(std::move(path));
        commit(close);
    }
    return true;
}
// Only the other jobs are painted here. Increase the history cost at
// oversubscribed cells so that repeated rip-ups find alternate corridors.
bool test(Job &j, int inc) {
    int total = 0;
    auto conflict = [&](int u, int k) {
        auto &c = board[u];
        if (!c.occ[k])
            return;
        total++;
        if (!inc)
            return;
        c.hist[k] += inc;
        if (k == VIA)
            c.hist[k] += inc;
        for (int d : ds)
            board[u + d].hist[k] += (k == VIA ? inc / 2 : inc / 4);
    };
    for (auto &p : j.paths)
        for (int u : p)
            conflict(u, j.k);
    for (int u : j.holes) {
        conflict(u, VIA);
        conflict(other(u), VIA);
    }
    return total;
}
void emit() {
    for (auto &j : jobs) {
        ++nettag;
        for (auto &p : j.paths)
            if (!p.empty())
                board[p.front()].target = board[p.back()].target = nettag;
        for (int u : j.holes)
            board[u].target = board[other(u)].target = nettag;
        for (int u : j.holes)
            cout << "V " << nets[j.n] << " " << X(u) * G + base << " " << Y(u) * G + base
                 << " 0 3\n";
        for (auto &path : j.paths) {
            if (path.empty())
                continue;
            int a = path[0];
            for (int i = 1; i < (int)path.size(); i++) {
                int b = path[i];
                if (Z(b) != Z(path[i - 1])) {
                    a = b;
                    continue;
                }
                if (i + 1 == (int)path.size() || board[b].target == nettag ||
                    b - path[i - 1] != path[i + 1] - b) {
                    if (a != b)
                        cout << "T " << nets[j.n] << " " << 3 * Z(a) << " " << X(a) * G + base
                             << " " << Y(a) * G + base << " " << X(b) * G + base << " "
                             << Y(b) * G + base << " " << 2 * rad[j.k] << "\n";
                    a = b;
                }
            }
        }
    }
}
int main(int argc, char **argv) {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    if (argc > 3)
        base = stoi(argv[3]);
    if (base < 0 || base >= G || !input()) {
        cerr << "invalid board or grid origin\n";
        return 3;
    }
    setup();
    int seed = argc > 1 ? stoi(argv[1]) : 32;
    int rounds = argc > 2 ? stoi(argv[2]) : 100;
    mt19937 gen(seed);
    vector<int> order(jobs.size());
    iota(order.begin(), order.end(), 0);
    shuffle(order.begin(), order.end(), gen);
    stable_sort(order.begin(), order.end(),
                [](int a, int b) { return jobs[a].score < jobs[b].score; });
    for (roundno = 0; roundno < rounds; roundno++) {
        if (roundno)
            shuffle(order.begin(), order.end(), gen);
        price = min(500, 38 + roundno * 18);
        weight = roundno < 3 ? 15 : 13;
        viaPrice = roundno < 5 ? 145 : 110;
        for (int i : order) {
            auto &j = jobs[i];
            if (!j.dirty)
                continue;
            if (roundno)
                paint(j, -1);
            if (!roundno || test(j, 0)) {
                if (!route(j, gen))
                    return 4;
            }
            paint(j, 1);
        }
        int bad = 0, leads = 0, holes = 0;
        for (auto &j : jobs) {
            paint(j, -1);
            j.dirty = test(j, 6 + min(roundno / 4, 14));
            paint(j, 1);
            if (j.dirty) {
                bad++;
                j.failures++;
                if (roundno == rounds - 1 && bad < 13)
                    cerr << nets[j.n] << " " << j.pins[0].name << " ";
            }
            leads += j.paths.size();
            holes += j.holes.size();
        }
        if (roundno < 4 || roundno % 5 == 0 || !bad || roundno == rounds - 1)
            cerr << " round " << roundno << " jobs " << jobs.size() << " leads " << leads
                 << " vias " << holes << " conflicts " << bad << " visits " << visited << "\n";
        if (!bad) {
            emit();
            return 0;
        }
    }
    return 2;
}
