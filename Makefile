CXX = g++
CXXFLAGS = -O3 -std=c++17 -Wall -fPIC -march=native

all: libengine.so

libengine.so: engine_core.cpp
	$(CXX) $(CXXFLAGS) -shared -o libengine.so engine_core.cpp

clean:
	rm -f libengine.so
