// Coupled two-face pin escape and internal bus routing for the TTL32 stack.
// nm on the document boundary. 0.1 mm search pitch. No pad or keepout moves.
#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <map>
#include <numeric>
#include <queue>
#include <random>
#include <sstream>
#include <string>
#include <utility>
#include <vector>
using namespace std;
constexpr int N = 1001, M = N * N, G = 100000, Inf = 1000000000;
int X(int u) { return u % N; }
int Y(int u) { return (u / N) % N; }
int Z(int u) { return u / M; }
int opp(int u) { return Z(u) ? u - M : u + M; }
int dv[] = {1, N + 1, N, N - 1, -1, -1 - N, -N, 1 - N};
int L;
enum { Sig, Power, Via };
int rad[] = {87500, 125000, 225000};
struct Cell {
    int block[3] = {}, occ[3] = {}, hist[3] = {};
    int prev = -1, dist = 0, tick = 0, close = 0;
};
struct Pin {
    int u, n, k;
    string label;
    bool pth;
    vector<int> lead;

    // For each occupied search cell cache this lead's own contribution.
    // This keeps conflict tests read-only even on dense boards.
    vector<int> own;
    int ownEnd = 0;
    int end() const { return pth ? u : lead.back(); }
};
struct Search {
    int f, g, u;
    bool operator<(const Search &b) const {
        if (f != b.f)
            return f > b.f;
        if (g != b.g)
            return g < b.g;
        return u > b.u;
    }
};
vector<Cell> face(2 * M);
vector<int> fixedholes(M);
vector<Pin> pins;
map<int, string> names;
map<int, vector<int>> group;
int stamp;
void combine(int &a, int n) {
    if (!a)
        a = n;
    else if (a != n)
        a = -1;
}
long long sq(long long i) { return i * i; }
bool margin(int u, int d) { return X(u) >= d && X(u) < N - d && Y(u) >= d && Y(u) < N - d; }
void obstacle(int x, int y, int z, int w, int h, int n, bool hole, bool line) {
    int r = line ? 87500 : 0;
    for (int j = max(0, (y - h - 500000) / G); j <= min(N - 1, (y + h + 500000) / G); ++j)
        for (int i = max(0, (x - w - 500000) / G); i <= min(N - 1, (x + w + 500000) / G); ++i) {
            long long d = sq(max(0, abs(G * i - x) - w)) + sq(max(0, abs(G * j - y) - h));
            int u = j * N + i + z * M;
            for (int k = 0; k < 3; k++) {
                // Round pad corners conservatively. The diagonal chord needs extra clearance.
                int clear = rad[k] + r + (line ? 161000 : (k == Via ? 152000 : 156000));
                if (d < sq(clear))
                    combine(face[u].block[k], k == Via && (hole || d < sq(251000)) ? -1 : n);
            }
            if (hole && d < sq(244000))
                combine(fixedholes[u % M], n);
        }
}
void readPins() {
    string kind, net, label;
    int n, x, y, z, w, h;
    while (cin >> kind >> n >> net >> label >> x >> y >> z >> w >> h) {
        names[n] = net;
        for (int k : {0, 1})
            if (z == k || z == 2) {
                if (kind == "pad")
                    obstacle(x, y, k, w / 2, h / 2, n, z == 2, false);
                else {
                    int steps = 1 + max(abs(w - x), abs(h - y)) / 50000;
                    for (int i = 0; i <= steps; i++)
                        obstacle(x + (long long)(w - x) * i / steps,
                                 y + (long long)(h - y) * i / steps, k, 0, 0, n, false, true);
                }
            }
        if (kind == "pad" && n > 0) {
            int u = (x + G / 2) / G + N * ((y + G / 2) / G) + (z == 1 ? M : 0);
            int k = net == "VCC" || net == "GND" ? Power : Sig;
            group[n].push_back(pins.size());
            pins.push_back({u, n, k, label, z == 2, {}, {}});
        }
    }
}
bool used(const Pin &p) {
    return p.k == Power || (group[p.n].size() > 1 && names[p.n].find("LED_ANODE_") != 0);
}
struct Offset {
    int d;
    array<int, 3> masks;
    int cost;
};
vector<Offset> st[3];
void setup() {
    for (int k = 0; k < 3; k++) {
        int range = k == Via ? 11 : 5;
        for (int y = -range; y <= range; y++)
            for (int x = -range; x <= range; x++) {
                int d = x * x + y * y;
                Offset a{x + y * N, {}, 0};
                for (int t = 0; t < 3; t++) {
                    int tol = (x && y ? 8000 : 0);
                    if (k == Via && t == Via)
                        tol = 0;
                    a.masks[t] = d * sq(G) < sq(rad[k] + rad[t] + 150000 + tol);
                }
                // Leave room for an internal 0.175 mm trace plus two 0.15 mm gaps
                // between 0.45 mm via annuli. Prefer 1.0 mm, with a stronger spacing
                // penalty below the 0.925 mm physical minimum for such a channel.
                if (k == Via && d < 100)
                    a.cost = d < 86 ? 240 + (86 - d) * 2 : 72 + (100 - d);
                if (a.masks[Via] || a.cost)
                    st[k].push_back(a);
            }
    }
}
void mark(int u, int k, int delta) {
    for (auto &a : st[k]) {
        int at = u + a.d;
        if (at < 0 || at >= M * 2)
            continue;
        Cell &c = face[at];
        for (int t = 0; t < 2; t++)
            c.occ[t] += delta * a.masks[t];
        c.occ[Via] += delta * a.masks[Via];
        c.close += delta * a.cost;
    }
}
void applyLead(Pin &p, int s) {
    if (s > 0) {
        p.own.resize(p.lead.size());
        for (size_t j = 0; j < p.lead.size(); ++j)
            p.own[j] = -face[p.lead[j]].occ[p.k];
        p.ownEnd = -face[p.end()].occ[Via];
    }
    for (int u : p.lead)
        mark(u, p.k, s);
    mark(p.end(), Via, s);
    mark(opp(p.end()), Via, s);
    if (s > 0) {
        for (size_t j = 0; j < p.lead.size(); ++j)
            p.own[j] += face[p.lead[j]].occ[p.k];
        p.ownEnd += face[p.end()].occ[Via];
    }
}
// Once all pads escape, move nearby vias away from one another only
// while preserving every existing clearance and each trace width.
int penalty = 50;
void polish(const vector<int> &order);
bool escape(Pin &p, bool final = false) {
    priority_queue<Search> q;
    ++stamp;
    auto push = [&](int v, int g, int from) {
        auto &c = face[v];
        if (c.tick == stamp && g >= c.dist)
            return;
        c.tick = stamp;
        c.dist = g;
        c.prev = from;
        q.push({g, g, v});
    };
    push(p.u, 0, -1);
    int best = Inf, last = -1;
    while (!q.empty()) {
        auto [f, g, u] = q.top();
        q.pop();
        auto &c = face[u];
        if (g >= best)
            break;
        if (g != c.dist)
            continue;
        if ((!c.block[Via] || c.block[Via] == p.n) && margin(u, 6)) {
            auto &o = face[opp(u)];
            int price = g + c.close + c.hist[Via] + !!c.occ[Via] * penalty;
            int extra = o.hist[Via] + !!o.occ[Via] * penalty;
            if (final) {
                price = g + c.close;
                extra = c.occ[Via] || o.occ[Via] ? Inf : 0;
            }
            if ((!o.block[Via] || o.block[Via] == p.n) && price + extra < best) {
                best = price + extra;
                last = u;
            }
        }
        int prev = c.prev < 0 ? 0 : u - c.prev;
        for (int k = 0; k < 8; k++) {
            int v = u + dv[k];
            if (!margin(v, 5))
                continue;
            auto &b = face[v];
            int block = b.block[p.k];
            if (block && block != p.n)
                continue;
            int bend = (!prev || prev == dv[k])
                           ? 0
                           : (prev == dv[(k + 1) % 8] || prev == dv[(k + 7) % 8] ? 18 : 95);
            if (final && b.occ[p.k])
                continue;
            int cost = g + (k % 2 ? 14 : 10) + bend +
                       (final ? 0 : b.hist[p.k] + (b.occ[p.k] ? penalty / 3 : 0));
            if (cost < best)
                push(v, cost, u);
        }
    }
    if (last < 0) {
        cerr << "No escape " << p.label << " " << X(p.u) << " " << Y(p.u) << "\n";
        return false;
    }
    p.lead.clear();
    for (int u = last; u != -1; u = face[u].prev)
        p.lead.push_back(u);
    reverse(p.lead.begin(), p.lead.end());
    return true;
}
bool conflict(Pin &p, int inc) {
    bool bad = false;
    auto check = [&](int u, int k, int own) {
        auto &c = face[u];
        if (c.occ[k] > own) {
            bad = true;
            c.hist[k] += inc * (k == Via ? 3 : 1);
        }
    };
    for (size_t j = 0; j < p.lead.size(); ++j)
        check(p.lead[j], p.k, p.own[j]);
    check(p.end(), Via, p.ownEnd);
    check(opp(p.end()), Via, 1);
    return bad;
}
bool breakout() {
    vector<int> order;
    for (size_t i = 0; i < pins.size(); i++)
        if (used(pins[i]) && !pins[i].pth)
            order.push_back(i);
    mt19937 gen(32);
    constexpr int rounds = 1000;
    for (int it = 0; it < rounds; it++) {
        penalty = min(2200, 70 + it * 36);
        shuffle(order.begin(), order.end(), gen);
        for (int i : order) {
            auto &p = pins[i];
            if (it > 1 && !conflict(p, 0))
                continue;
            if (it)
                applyLead(p, -1);
            if (!escape(p))
                return false;
            applyLead(p, 1);
        }
        int count = 0, near = 0;
        for (int i : order) {
            auto &p = pins[i];
            if (conflict(p, 12 + it / 4)) {
                count++;
                if (it == rounds - 1 && count < 10)
                    cerr << p.label << " " << X(p.u) << " " << Y(p.u) << "\n";
            }
            near += face[p.end()].close > 240 + 86 * 2;
        }
        if (it < 4 || !(it % 10) || !count)
            cerr << "escape " << it << " conflicts " << count << " escapes " << order.size()
                 << " close " << near << "\n";
        if (!count) {
            polish(order);
            for (int i : order)
                if (conflict(pins[i], 0))
                    return false;
            return true;
        }
    }
    return false;
}
void polish(const vector<int> &order) {
    for (int pass = 0; pass < 3; pass++)
        for (int i : order) {
            auto &p = pins[i];
            if (face[p.end()].close <= 240 + 86 * 2)
                continue;
            applyLead(p, -1);
            vector<int> prev = p.lead;
            int cost = face[p.end()].close;
            if (!escape(p, true) || face[p.end()].close >= cost)
                p.lead = std::move(prev);
            applyLead(p, 1);
        }
}
void track(ostream &out, int n, int z, int a, int b, int width) {
    if (a == b)
        return;
    out << "T " << names[n] << " " << z << " " << X(a) * G << " " << Y(a) * G << " " << X(b) * G
        << " " << Y(b) * G << " " << width << "\n";
}
void exportPads() {
    for (auto &p : pins)
        if (!p.pth && used(p)) {
            int v = p.end();
            int a = p.u;
            for (int i = 1; i < (int)p.lead.size(); i++) {
                int b = p.lead[i];
                if (i + 1 == (int)p.lead.size() || b - p.lead[i - 1] != p.lead[i + 1] - b) {
                    track(cout, p.n, Z(v) ? L - 1 : 0, a, b, rad[p.k] * 2);
                    a = b;
                }
            }
            cout << "V " << names[p.n] << " " << X(v) * G << " " << Y(v) * G << " " << 0 << " "
                 << L - 1 << "\n";
        }
}
// A frontier token represents a whole set of equivalent copper layers. Split
// it only when an obstacle rules out part of the set. A drill can reunite the
// frontier across layers, provided both faces and every inner layer are clear.
using Mask = unsigned int;
struct Part {
    int index = 0;
    Mask busy = 0, seen = 0;
    bool noDrill = false;
    Mask avoid = 0;
    int tick = 0;
};
struct Node {
    int f, g, u, from, drill;
    Mask plane;
    bool operator<(const Node &b) const {
        if (f != b.f)
            return f > b.f;
        if (g != b.g)
            return g < b.g;
        return u > b.u;
    }
};
struct Pair {
    int a, b, d;
};
vector<Part> inside(M);
vector<Pair> links;
int cost(int a, int b) {
    int x = abs(X(a) - X(b)), y = abs(Y(a) - Y(b));
    return max(x, y) * 10 + min(x, y) * 4;
}
void coverVia(int u, int which) {
    for (auto &a : st[Via]) {
        int v = u + a.d;
        if (v < 0 || v >= M)
            continue;
        if (a.masks[Sig])
            combine(inside[v].index, which);
        if (a.masks[Via] || a.cost)
            inside[v].noDrill = true;
    }
}
void loadInner() {
    for (int u = 0; u < M; u++) {
        auto &c = inside[u];
        if (face[u].block[Via] || face[u + M].block[Via] || face[u].occ[Via] ||
            face[u + M].occ[Via])
            c.noDrill = true;
        if (!margin(u, 5))
            c.index = -1;
    }
    for (int i = 0; i < (int)pins.size(); i++)
        if (used(pins[i]) && !pins[i].pth)
            coverVia(pins[i].end() % M, i + 1);
    for (auto &[n, ids] : group) {
        if (!used(pins[ids[0]]) || pins[ids[0]].k == Power)
            continue;
        vector<int> best(ids.size(), Inf), src(ids.size());
        int u = 0;
        for (int k = 1; k < (int)ids.size(); k++) {
            int next = -1;
            best[u] = -1;
            for (int j = 0; j < (int)ids.size(); j++)
                if (best[j] > 0) {
                    int d = cost(pins[ids[j]].end(), pins[ids[u]].end());
                    if (d < best[j]) {
                        best[j] = d;
                        src[j] = u;
                    }
                    if (next < 0 || best[next] > best[j])
                        next = j;
                }
            links.push_back({ids[src[next]], ids[next], best[next]});
            u = next;
        }
    }
}
vector<Mask> history(M);
vector<int> drillHist(M);
struct Route {
    Pair e;
    vector<pair<int, Mask>> path;
    vector<int> drills;
    string text;
    int fails = 0;
    bool blocked(bool penalize) {
        bool fail = false;
        for (auto [u, layer] : path) {
            auto &c = inside[u];
            if ((c.busy & layer) || c.index == -1) {
                fail = true;
                if (!penalize)
                    continue;
                history[u] |= layer;
                if (c.index == -1)
                    for (auto &a : st[Sig])
                        if (a.masks[Via])
                            drillHist[u + a.d] += 80;
            }
        }

        for (auto u : drills)
            if (inside[u].noDrill || inside[u].avoid) {
                fail = true;
                if (!penalize)
                    continue;
                drillHist[u] += 170;
                for (auto &a : st[Via])
                    if (a.masks[Sig])
                        history[u + a.d] |= inside[u].avoid;
            }
        return fail;
    }
    void place() {
        for (int u : drills)
            coverVia(u, -1);
        for (auto [u, layer] : path)
            for (auto &s : st[Sig]) {
                auto &d = inside[u + s.d];
                if (s.masks[Sig])
                    d.busy |= layer;
                if (s.masks[Via])
                    d.avoid |= layer;
            }
    }
};
long long visits = 0;
Mask all;
vector<Node> done;
vector<Node> heap;
bool trace(Pair e, int budget, int viaPrice, int bias, Route &route, ostream &out, bool soft) {
    int a = pins[e.a].end() % M, b = pins[e.b].end() % M, n = pins[e.a].n;
    ++stamp;
    heap.clear();
    done.clear();
    auto push = [&](int v, Mask mask, int g, int prev, int drill) {
        auto &c = inside[v];
        if (c.tick != stamp) {
            c.tick = stamp;
            c.seen = 0;
        }
        mask &= ~c.seen;
        if (soft && (mask & c.busy)) {
            Mask extra = mask & c.busy;
            int h = g + 40 + (extra & history[v] ? 62 : 0);
            heap.push_back({h + cost(v, b) * bias / 10, h, v, prev, drill, extra});
            push_heap(heap.begin(), heap.end());
        }
        mask &= ~c.busy;
        if (soft && (mask & history[v])) {
            int h = g + 55;
            heap.push_back({h + cost(v, b) * bias / 10, h, v, prev, drill, mask & history[v]});
            push_heap(heap.begin(), heap.end());
            mask &= ~history[v];
        }
        if (!mask)
            return;
        heap.push_back({g + cost(v, b) * bias / 10, g, v, prev, drill, mask});
        push_heap(heap.begin(), heap.end());
    };
    push(a, all, 0, -1, -1);
    while (!heap.empty()) {
        pop_heap(heap.begin(), heap.end());
        auto node = heap.back();
        heap.pop_back();
        int u = node.u, from = node.from, g = node.g;
        auto &c = inside[u];
        node.plane &= ~c.seen;
        if (!node.plane)
            continue;
        if (--budget <= 0)
            return false;
        c.seen |= node.plane;
        int here = done.size();
        done.push_back(node);
        visits++;
        if (u == b) {
            int last = b, dir = 0;
            Mask layer = 0;
            for (int i = here; i >= 0; i = done[i].from) {
                auto &p = done[i];
                int cur = p.u;
                if (!layer) {
                    // Match the natural heading of a route to a bank of alternating layers.
                    Mask favored =
                        (abs(X(a) - X(b)) > abs(Y(a) - Y(b)) ? 0x55555555u : 0xaaaaaaaau) & p.plane;
                    Mask m = favored ? favored : p.plane;
                    layer = m & -m;
                }
                int z = 1 + __builtin_ctz(layer);
                if (z >= L / 2 - 1)
                    z += 2;
                route.path.emplace_back(cur, layer);
                int nxt = p.from < 0 ? -1 : done[p.from].u;
                int delta = nxt < 0 ? 0 : cur - nxt;
                if (!delta || (dir && dir != delta)) {
                    track(out, n, z, last, cur, 175000);

                    last = cur;
                }
                if (nxt == cur) {
                    route.drills.push_back(cur);
                    layer = 0;
                    out << "V " << names[n] << " " << X(cur) * G << " " << Y(cur) * G << " 0 "
                        << L - 1 << "\n";
                }

                dir = delta;
            }
            return true;
        }
        int prev = from == -1 ? 0 : u - done[from].u;
        for (int k = 0; k < 8; k++) {
            int v = u + dv[k];
            auto &t = inside[v];
            if ((t.index && t.index != e.a + 1 && t.index != e.b + 1) ||
                (fixedholes[v] && fixedholes[v] != n))
                continue;
            int bend = !prev || prev == dv[k]
                           ? 0
                           : (prev == dv[(k + 7) % 8] || prev == dv[(k + 1) % 8] ? 19 : 105);
            push(v, node.plane, g + (k % 2 ? 14 : 10) + bend, here, node.drill);
        }
        if (!c.noDrill && c.seen != all && viaPrice && margin(u, 6) &&
            (node.drill < 0 || cost(u, node.drill) >= 110)) {
            if (!c.avoid || soft) {
                push(u, all,
                     g + viaPrice + (soft ? drillHist[u] : 0) + __builtin_popcount(c.avoid) * 175,
                     here, u);
            }
        }
    }
    return false;
}
bool signals() {
    loadInner();
    all = (1u << (L - 4)) - 1;
    stable_sort(links.begin(), links.end(), [](auto &a, auto &b) { return a.d > b.d; });
    auto base = inside;
    vector<Route> routes;
    for (auto &e : links)
        routes.push_back({e, {}, {}, {}});
    vector<int> todo(links.size()), active;
    iota(todo.begin(), todo.end(), 0);
    mt19937 rng(74);
    for (int iter = 0; iter < 46; iter++) {
        vector<int> next;
        for (int id : todo) {
            auto &route = routes[id];
            route.path.clear();
            route.drills.clear();
            auto e = route.e;
            if ((route.fails & 1))
                swap(e.a, e.b);
            ostringstream str;
            auto attempt = [&](int limit, int price, int weight, bool reverse = false,
                               bool negotiate = false) {
                return trace(reverse ? Pair{e.b, e.a, e.d} : e, limit, price, weight, route, str,
                             negotiate);
            };
            // Smaller stacks have fewer layer choices and benefit from a deeper hard
            // search. Allow temporary collisions only after both directions stall.
            bool ok =
                L <= 14 ? (attempt(9000, 180, 15) || attempt(20000, 125, 18, true) ||
                           attempt(100000, 100, 21))
                        : (attempt(11000, 155, 14) || attempt(iter ? 52000 : 16000, 105, 17, true));
            if (!ok)
                ok = attempt(95000, 155, 13, false, true) || attempt(200000, 125, 15, true, true);
            if (!ok) {
                cerr << "No path for " << pins[e.a].label << " " << pins[e.b].label << "\n";
                return false;
            }
            route.text = str.str();
            route.place();
            active.push_back(id);
        }
        // Replay newest routes first. An earlier route must be completely
        // disjoint from all accepted copper, or go back into the work queue.
        // History costs break repeating two-route conflicts near convergence.
        inside = base;
        vector<int> keep;
        for (auto it = active.rbegin(); it != active.rend(); it++) {
            auto &route = routes[*it];
            if (route.blocked(iter >= 6 && todo.size() < 15)) {
                route.fails++;
                next.push_back(*it);
            } else {
                route.place();
                keep.push_back(*it);
            }
        }
        reverse(keep.begin(), keep.end());
        active.swap(keep);
        if (iter < 5 || !(iter % 10) || next.empty())
            cerr << "round " << iter << " displaced " << next.size() << " visits " << visits
                 << "\n";
        if (next.empty()) {
            int transfers = 0;
            for (auto &route : routes) {
                cout << route.text;
                transfers += route.drills.size();
            }
            cerr << "edges " << links.size() << " missed 0 transfers " << transfers << "\n";
            return true;
        }
        if ((iter >= 4 && next.size() > 100) || (iter >= 10 && next.size() > 36))
            return false;
        shuffle(next.begin(), next.end(), rng);
        todo.swap(next);
    }
    return false;
}
int main(int argc, char **argv) {
    ios::sync_with_stdio(false);
    cin.tie(nullptr);
    L = argc > 1 ? stoi(argv[1]) : 12;
    if (L < 6 || L > 34 || L % 2)
        return 3;
    readPins();
    setup();
    if (!cin.eof() || pins.empty() || !breakout())
        return 1;
    exportPads();
    if (!signals())
        return 2;
}
