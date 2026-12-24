// Small k-way hypergraph refinement of IDC card positions. Each crossing net costs one
// contact per incident card, independent of its on-card pin count. No electrical changes.
#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <iostream>
#include <random>
#include <string>
#include <vector>
using namespace std;
using Mask = uint64_t;
struct Node {
    int c, w;
    string ref;
    vector<int> nets;
};
struct Net {
    Mask set = 0;
    int count[64] = {};
};
struct Board {
    int area = 0, rows = 0, pins = 0;
};
vector<Node> v;
vector<Net> nets;
Board b[64];
int cards, n, m, limit, header;
double sq(double a) { return a * a; }
double score(int j) {
    auto q = b[j];
    return q.pins + .0016 * sq(q.pins) + .06 * sq(max(0, q.pins - 240)) +
           4 * sq(max(0, q.pins - 280)) + sq(double(q.area) / 2300.) +
           sq(max(0, q.area - limit) / 50.) + 5000 * sq(max(0, q.rows - (j == header ? 1 : 2))) +
           2000 * sq(max(0, 1 - q.rows));
}
void moveNode(int i, int dest) {
    auto &p = v[i];
    int src = p.c;
    for (int k : p.nets) {
        auto &a = nets[k];
        Mask old = a.set;
        if (src >= 0 && --a.count[src] == 0)
            a.set ^= Mask(1) << src;
        if (!a.count[dest]++)
            a.set |= Mask(1) << dest;
        Mask before = (old & (old - 1)) ? old : 0, after = (a.set & (a.set - 1)) ? a.set : 0;
        for (auto x = before ^ after; x; x &= x - 1)
            b[__builtin_ctzll(x)].pins += (after & x & -x) ? 1 : -1;
    }
    if (src >= 0) {
        b[src].area -= p.w;
        b[src].rows -= p.ref[0] == '@';
    }
    b[dest].area += p.w;
    b[dest].rows += p.ref[0] == '@';
    p.c = dest;
}
int main(int argc, char **argv) {
    int seed = argc > 1 ? atoi(argv[1]) : 123;
    cin >> cards >> n >> m;
    assert(cards <= 64);
    v.resize(n);
    nets.resize(m);
    int total = 0;
    for (auto &p : v) {
        cin >> p.c >> p.ref >> p.w;
        if (p.ref == "HEADER")
            header = p.c;
        total += p.w;
    }
    limit = total / cards + 300;
    for (int k = 0; k < m; k++) {
        int r, i;
        cin >> r;
        while (r--) {
            cin >> i;
            v[i].nets.push_back(k);
        }
    }
    mt19937 rng(seed);
    for (int i = 0; i < n; i++) {
        int j = v[i].c;
        v[i].c = -1;
        moveNode(i, j);
    }
    vector<int> row, plain;
    for (int i = 0; i < n; i++)
        if (v[i].ref != "HEADER") {
            if (v[i].ref == "@DB")
                moveNode(i, header);
            else if (v[i].ref.front() == '@')
                row.push_back(i);
            else
                plain.push_back(i);
        }
    double cost = 0;
    for (int j = 0; j < cards; j++)
        cost += score(j);
    for (int r = 0; r < 600000; r++) {
        auto &list = (rng() % 16 == 0) ? row : plain;
        int i = list[rng() % list.size()], a = v[i].c, d = rng() % cards;
        if (rng() % 3 && !v[i].nets.empty()) {
            Mask bits = nets[v[i].nets[rng() % v[i].nets.size()]].set & ~(Mask(1) << a);
            if (bits) {
                int sel = rng() % __builtin_popcountll(bits);
                while (sel--)
                    bits &= bits - 1;
                d = __builtin_ctzll(bits);
            }
        }
        int alt = -1;
        if (rng() % 4 == 0) {
            alt = list[rng() % list.size()];
            d = v[alt].c;
        }
        if (a == d)
            continue;
        // Moving a net between one and two cards can change the cost of a third card.
        moveNode(i, d);
        if (alt >= 0)
            moveNode(alt, a);
        double updated = 0;
        for (int j = 0; j < cards; j++)
            updated += score(j);
        double temp = 2.4 * exp(-4.7 * r / 600000.);
        if (updated <= cost || generate_canonical<double, 32>(rng) < exp((cost - updated) / temp))
            cost = updated;
        else {
            if (alt >= 0)
                moveNode(alt, d);
            moveNode(i, a);
        }
    }
    int mx = 0, ma = 0, sum = 0;
    for (int j = 0; j < cards; j++) {
        mx = max(mx, b[j].pins);
        ma = max(ma, b[j].area);
        sum += b[j].pins;
        assert(b[j].rows <= 2 && b[j].rows > 0 && (j != header || b[j].rows == 1));
    }
    cerr << cards << " cards, " << sum << " terminals, peak " << mx << " area " << ma << "\n";
    for (auto &p : v)
        cout << p.ref << " " << p.c << "\n";
}
