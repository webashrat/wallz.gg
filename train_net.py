"""Train the wallz policy+value MLP and export weights for C++ inference.

Net (NNUE-style dense, easy to port to C++):
    in(326) -> Linear+ReLU(256) -> Linear+ReLU(256)
            -> policy head Linear(209)
            -> value  head Linear(1) + tanh
Loss = soft-target cross-entropy (policy) + MSE (value).

Weights are dumped to net_weights.bin as raw little-endian float32 in this order
(each W is row-major [out][in]):
    W1[H*IN] b1[H]  W2[H*H] b2[H]  Wp[POL*H] bp[POL]  Wv[H] bv[1]
The C++ side hardcodes IN/H/POL and reads the file in the same order.
"""

import glob
import sys

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

import net_features as nf

IN = nf.INPUT_SIZE      # 326
POL = nf.POLICY_SIZE    # 209
H = 256


class Net(nn.Module):
    def __init__(self):
        super().__init__()
        self.l1 = nn.Linear(IN, H)
        self.l2 = nn.Linear(H, H)
        self.policy = nn.Linear(H, POL)
        self.value = nn.Linear(H, 1)

    def forward(self, x):
        h = F.relu(self.l1(x))
        h = F.relu(self.l2(h))
        return self.policy(h), torch.tanh(self.value(h)).squeeze(-1)


def load_data(pattern="selfplay_data_*.npz"):
    files = sorted(glob.glob(pattern))
    if not files:
        raise SystemExit(f"no data files matching {pattern}")
    X, P, Z = [], [], []
    for f in files:
        d = np.load(f)
        X.append(d["X"]); P.append(d["P"]); Z.append(d["Z"])
        print(f"  {f}: {d['X'].shape[0]} positions")
    X = np.concatenate(X); P = np.concatenate(P); Z = np.concatenate(Z)
    print(f"total: {X.shape[0]} positions")
    return (torch.from_numpy(X).float(),
            torch.from_numpy(P).float(),
            torch.from_numpy(Z).float())


def export_weights(net, path="net_weights.bin"):
    order = ["l1.weight", "l1.bias", "l2.weight", "l2.bias",
             "policy.weight", "policy.bias", "value.weight", "value.bias"]
    sd = net.state_dict()
    with open(path, "wb") as fh:
        for k in order:
            fh.write(sd[k].detach().cpu().numpy().astype("<f4").tobytes())
    print(f"exported weights -> {path}")


def train(epochs=40, batch=256, lr=1e-3, seed=0):
    torch.manual_seed(seed)
    X, P, Z = load_data()
    n = X.shape[0]
    net = Net()
    opt = torch.optim.Adam(net.parameters(), lr=lr, weight_decay=1e-4)
    idx = np.arange(n)
    rng = np.random.default_rng(seed)
    for ep in range(epochs):
        rng.shuffle(idx)
        tot_p = tot_v = 0.0
        nb = 0
        for i in range(0, n, batch):
            b = idx[i:i + batch]
            xb, pb, zb = X[b], P[b], Z[b]
            logits, val = net(xb)
            logp = F.log_softmax(logits, dim=1)
            ploss = -(pb * logp).sum(1).mean()      # soft-target cross-entropy
            vloss = F.mse_loss(val, zb)
            loss = ploss + vloss
            opt.zero_grad(); loss.backward(); opt.step()
            tot_p += ploss.item(); tot_v += vloss.item(); nb += 1
        if ep % 5 == 0 or ep == epochs - 1:
            # top-1 policy agreement with the visit-count argmax
            with torch.no_grad():
                pred = net(X)[0].argmax(1)
                tgt = P.argmax(1)
                acc = (pred == tgt).float().mean().item()
            print(f"epoch {ep:>3}  policy_ce={tot_p/nb:.3f}  "
                  f"value_mse={tot_v/nb:.3f}  top1_acc={acc:.3f}")
    export_weights(net)
    torch.save(net.state_dict(), "net.pt")
    return net


if __name__ == "__main__":
    ep = int(sys.argv[1]) if len(sys.argv) > 1 else 40
    train(epochs=ep)
