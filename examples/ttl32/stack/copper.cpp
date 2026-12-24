// Grid routes on the two signal layers. Vias span both inner reference planes.
// All dimensions in the input and output are nm. Preserve placed pad coordinates.
#include <algorithm>
#include <array>
#include <cmath>
#include <iostream>
#include <map>
#include <queue>
#include <string>
#include <sstream>
#include <random>
#include <tuple>
#include <vector>
using namespace std;
constexpr int G = 100000, N = 1001, M = N * N, P = 2 * M, SR = 87500, PR = 125000, VR = 225000;
constexpr int dv[] = {1, N + 1, N, N - 1, -1, -1 - N, -N, 1 - N};
int X(int u) { return u % N; }
int Y(int u) { return (u / N) % N; }
int side(int u) { return u / M; }
int idx(int x, int y, int z) { return x + N * y + M * z; }
int opp(int u) { return u >= M ? u - M : u + M; }
int round_grid(double x) { return lround(x / G); }
struct Site {
    int sig = 0, pwr = 0, via = 0, via_net = 0, source = 0, links = 0, dist = 0, prev = -1,
        epoch = 0;
};
vector<Site> grid(P);
int epoch = 0;
// A reversible edit set for exploring permutations of eight breakout leads.
vector<pair<int, Site>> undo;
bool trying = false;
void save(int k) {
    if (trying)
        undo.emplace_back(k, grid[k]);
}
void restore() {
    while (!undo.empty()) {
        auto &item = undo.back();
        grid[item.first] = item.second;
        undo.pop_back();
    }
}

int id(int x, int y, int z) { return idx(clamp(x, 0, N - 1), clamp(y, 0, N - 1), z); }
void add(int &slot, int net) {
    if (!slot)
        slot = net;
    else if (slot != net)
        slot = -1;
}
void block(int x, int y, int z, int halfw, int halfh, int radius, int net, bool drilled, bool pad) {
    // Extra 18um covers the sagitta of one diagonal grid step at the
    // smallest exclusion radius. Never allow a new drill in an existing pad.
    int ext = radius + VR + 170000;
    int l = max(0, (x - halfw - ext) / G), r = min(N - 1, (x + halfw + ext) / G);
    int b = max(0, (y - halfh - ext) / G), t = min(N - 1, (y + halfh + ext) / G);
    int clearance = radius + (pad ? 154000 : 162000);
    auto sq = [](long long n) { return n * n; };
    for (int j = b; j <= t; j++)
        for (int i = l; i <= r; i++) {
            auto d = sq(max(0, abs(i * G - x) - halfw)) + sq(max(0, abs(j * G - y) - halfh));
            int loc = idx(i, j, z);
            save(loc);
            Site &a = grid[loc];
            if (d < sq(clearance + SR))
                add(a.sig, net);
            if (d < sq(clearance + PR))
                add(a.pwr, net);
            if (d < sq(clearance + VR))
                add(a.via, (drilled || pad) ? -1 : net);
        }
}
void mark(int u, int net, int rad) {
    block(X(u) * G, Y(u) * G, side(u), 0, 0, rad, net, rad == VR, false);
    grid[u].source = net;
    if (rad == VR)
        grid[u].via_net = net;
}
bool free_for(int taken, int net) { return taken == 0 || taken == net; }
bool drill(int u, int net) {
    return X(u) >= 6 && X(u) < N - 6 && Y(u) >= 6 && Y(u) < N - 6 && free_for(grid[u].via, net) &&
           free_for(grid[opp(u)].via, net);
}
struct Pad {
    int u;
    string name;
    bool thru;
};
map<int, vector<Pad>> nets;
map<int, string> names;
struct Edge {
    int cost, n, a, b;
};
int estimate(int a, int b) {
    int x = abs(X(a) - X(b)), y = abs(Y(a) - Y(b));
    return 10 * max(x, y) + 4 * min(x, y) + (side(a) != side(b) ? 255 : 0);
}
struct Step {
    int f, g, u;
    bool operator<(const Step &other) const {
        if (f != other.f)
            return f > other.f;
        if (g != other.g)
            return g < other.g;
        return u > other.u;
    }
};
bool escape(int s, int t, int n, bool power, int budget) {
    int serial = ++epoch;
    priority_queue<Step> q;
    auto push = [&](int v, int d, int u) {
        auto &a = grid[v];
        if (a.epoch == serial && d >= a.dist)
            return;
        a.epoch = serial;
        a.dist = d;
        a.prev = u;
        q.push({d + (power ? 0 : estimate(v, t) * 12 / 10), d, v});
    };
    if (!free_for(power ? grid[s].pwr : grid[s].sig, n))
        return false;
    push(s, 0, -1);
    int end = -1;
    while (!q.empty() && budget-- > 0) {
        auto step = q.top();
        q.pop();
        int u = step.u;
        auto &a = grid[u];
        if (a.dist != step.g)
            continue;
        if (power ? (a.source == n || drill(u, n)) : u == t) {
            end = u;
            break;
        }
        int old = a.prev == -1 ? 0 : u - a.prev;
        for (int k = 0; k < 8; k++) {
            int v = u + dv[k];
            if (X(v) < 4 || X(v) >= N - 4 || Y(v) < 4 || Y(v) >= N - 4)
                continue;
            auto &b = grid[v];
            if (!free_for(power ? b.pwr : b.sig, n))
                continue;
            int penalty = 0;
            if (old && abs(old) != M && old != dv[k]) {
                if (old == dv[(k + 1) % 8] || old == dv[(k + 7) % 8])
                    penalty = 23;
                else
                    penalty = 100;
            }
            int cost = (k % 2 ? 14 : 10) + penalty;
            if (b.source == n)
                cost = 3;
            push(v, step.g + cost, u);
        }
        if (!power && abs(old) != M && (a.via_net == n || drill(u, n)))
            push(opp(u), step.g + (a.via_net == n ? 5 : 255), u);
    }
    if (end < 0)
        return false;
    int radius = power ? PR : SR;
    auto via = [&](int u) {
        if (grid[u].via_net == n)
            return;
        cout << "V " << names[n] << " " << X(u) * G << " " << Y(u) * G << "\n";
        mark(u, n, VR);
        mark(opp(u), n, VR);
    };
    if (power && grid[end].source != n)
        via(end);
    int last = end;
    for (int u = end; u >= 0;) {
        int v = grid[u].prev;
        mark(u, n, radius);
        if (v < 0)
            break;
        if (side(u) != side(v)) {
            via(u);
            last = v;
        } else if (grid[u].links & (1 << (find(begin(dv), std::end(dv), v - u) - begin(dv)))) {
            last = v;
        } else if (grid[v].prev < 0 || u - v != v - grid[v].prev || grid[v].source == n) {
            cout << "T " << names[n] << " " << side(u) << " " << X(last) * G << " " << Y(last) * G
                 << " " << X(v) * G << " " << Y(v) * G << " " << radius * 2 << "\n";
            last = v;
        }
        if (side(u) == side(v)) {
            int k = int(find(begin(dv), std::end(dv), v - u) - begin(dv));
            save(u);
            save(v);
            grid[u].links |= 1 << k;
            grid[v].links |= 1 << ((k + 4) % 8);
        }
        u = v;
    }
    return true;
}
int main() {
    ios::sync_with_stdio(false);
    int n, x, y, z, w, h;
    string kind, name, net;
    while (cin >> kind >> n >> net >> name >> x >> y >> z >> w >> h) {
        names[n] = net;
        for (int k : {0, 1})
            if (z == k || z == 2) {
                if (kind == "pad" || kind == "keep")
                    block(x, y, k, w / 2, h / 2, 0, n, z == 2, true);
                else if (kind == "via")
                    mark(id(round_grid(x), round_grid(y), k), n, VR);
                else if (kind == "line") {
                    int steps = 1 + max(abs(w - x), abs(h - y)) / 60000;
                    for (int i = 0; i <= steps; i++)
                        block(x + (long long)(w - x) * i / steps,
                              y + (long long)(h - y) * i / steps, k, 0, 0, SR, n, false, false);
                }
            }
        if (kind == "pad" && n > 0) {
            int u = id(round_grid(x), round_grid(y), z == 2 ? 0 : z);
            nets[n].push_back({u, name, z == 2});
            if (z == 2 && (net == "VCC" || net == "GND"))
                grid[u].source = grid[opp(u)].source = n;
        }
    }
    vector<Edge> edges;
    vector<pair<int, Pad>> power;
    for (auto &[n, pp] : nets) {
        if (names[n] == "VCC" || names[n] == "GND") {
            for (auto &p : pp)
                if (!p.thru)
                    power.emplace_back(n, p);
            continue;
        }
        if (pp.size() < 2 || names[n].rfind("LED_ANODE_", 0) == 0)
            continue;
        vector<int> dist(pp.size(), 10000000), from(pp.size(), 0);
        int cur = 0;
        for (int i = 1; i < int(pp.size()); i++) {
            dist[cur] = -1;
            int close = -1;
            for (int j = 0; j < int(pp.size()); j++)
                if (dist[j] >= 0) {
                    int cost = estimate(pp[cur].u, pp[j].u);
                    if (cost < dist[j]) {
                        dist[j] = cost;
                        from[j] = cur;
                    }
                    if (close < 0 || dist[j] < dist[close])
                        close = j;
                }
            edges.push_back({dist[close], n, from[close], close});
            cur = close;
        }
    }
    // Route the 1:1 LED series chains before the longer machine buses.
    map<string, vector<Edge>> banks;
    for (auto &e : edges) {
        auto &p = nets[e.n];
        if (p[e.a].name.rfind("RL", 0) == 0 || p[e.b].name.rfind("RL", 0) == 0) {
            string ic = p[e.a].name.front() == 'U' ? p[e.a].name : p[e.b].name;
            e.cost -= 50000;
            banks[ic.substr(0, ic.find('-'))].push_back(e);
        }
    }
    stable_sort(edges.begin(), edges.end(), [](auto &a, auto &b) { return a.cost < b.cost; });
    stable_sort(power.begin(), power.end(),
                [](auto &a, auto &b) { return a.second.name.front() > b.second.name.front(); });
    for (auto &[n, p] : power)
        if (!escape(p.u, 0, n, true, 3500))
            cout << "F " << names[n] << " " << p.name << " PLANE\n";
    mt19937 rng(32);
    // Evaluate and replay the identical bidirectional search, including failed starts.
    auto draw = [&](const Edge &e) {
        auto &pads = nets[e.n];
        int a = pads[e.a].u, b = pads[e.b].u;
        return escape(a, b, e.n, false, 13500) || escape(b, a, e.n, false, 13500);
    };
    for (auto &[ref, bank] : banks) {
        int best = -1;
        vector<Edge> order;
        stable_sort(bank.begin(), bank.end(), [](auto &a, auto &b) { return a.cost < b.cost; });
        for (int iter = 0; iter < 48; iter++) {
            if (iter == 1)
                reverse(bank.begin(), bank.end());
            else if (iter > 1)
                shuffle(bank.begin(), bank.end(), rng);
            if (iter >= 2)
                for (auto &e : bank)
                    if (rng() & 1)
                        swap(e.a, e.b);
            trying = true;
            int ok = 0;
            ostringstream tmp;
            auto *old = cout.rdbuf(tmp.rdbuf());
            for (const auto &e : bank)
                ok += draw(e);
            cout.rdbuf(old);
            trying = false;
            restore();
            if (ok > best) {
                order = bank;
                best = ok;
            }
            if (ok == int(bank.size()))
                break;
        }
        for (auto e : order) {
            auto a = nets[e.n][e.a], b = nets[e.n][e.b];
            if (!draw(e))
                cout << "F " << names[e.n] << " " << a.name << " " << b.name << "\n";
        }
    }
    for (auto e : edges) {
        if (e.cost < 0)
            continue;
        auto a = nets[e.n][e.a], b = nets[e.n][e.b];
        if (a.thru)
            a.u = (a.u % M) + side(b.u) * M;
        if (b.thru)
            b.u = (b.u % M) + side(a.u) * M;
        if (!escape(a.u, b.u, e.n, false, 41000) && !escape(b.u, a.u, e.n, false, 11000))
            cout << "F " << names[e.n] << " " << a.name << " " << b.name << "\n";
    }
}
