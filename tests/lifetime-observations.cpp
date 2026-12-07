#include <QCoreApplication>
#include <QEvent>
#include <QMetaObject>
#include <QObject>
#include <QPointer>

#include <cstdlib>
#include <iostream>
#include <memory>
#include <vector>

namespace {
void observe(bool condition, const char* label)
{
    std::cout << (condition ? "ok: " : "error: ") << label << std::endl;
    if (!condition)
        std::exit(1);
}

struct Tracked {
    bool& destroyed;
    ~Tracked() { destroyed = true; }
};

void vectorObservations()
{
    QPointer<QObject> child;
    {
        QObject parent;
        auto* borrowed = new QObject(&parent);
        child = borrowed;
        std::vector<QObject*> objects{borrowed};
        objects.erase(objects.begin());
        observe(objects.empty() && child && borrowed->parent() == &parent,
                "erasing a raw pointer preserves the QObject");
    }
    observe(child.isNull(), "the Qt parent still destroys the QObject");

    bool erased = false;
    bool remaining = false;
    {
        std::vector<std::unique_ptr<Tracked>> owners;
        owners.emplace_back(new Tracked{erased});
        owners.emplace_back(new Tracked{remaining});
        Tracked* const borrowed = owners[1].get();
        owners.erase(owners.begin());
        observe(erased && !remaining && owners[0].get() == borrowed,
                "erase destroys only the removed unique_ptr pointee");
    }

    std::vector<int> values{42};
    auto* const stable = &values.front();
    const auto capacity = values.capacity();
    values.reserve(capacity);
    observe(&values.front() == stable && *stable == 42,
            "reserve at current capacity preserves the value borrow");
    values.reserve(capacity + 1);
    observe(values.capacity() > capacity && values.front() == 42,
            "reserve beyond capacity reallocates value storage");

    std::vector<std::unique_ptr<int>> owners;
    owners.push_back(std::make_unique<int>(42));
    int* const pointee = owners.front().get();
    owners.reserve(owners.capacity() + 1);
    observe(owners.front().get() == pointee && *pointee == 42,
            "moving unique_ptr elements during reserve preserves their pointees");
}

void deferredObservations()
{
    QPointer<QObject> pending = new QObject;
    pending->deleteLater();
    observe(!pending.isNull(), "deleteLater preserves liveness until delivery");
    QCoreApplication::sendPostedEvents(nullptr, QEvent::DeferredDelete);
    observe(pending.isNull(), "DeferredDelete delivery ends liveness");

    QObject context;
    QPointer<QObject> captured = new QObject;
    bool called = false;
    bool skipped = false;
    observe(QMetaObject::invokeMethod(&context, [captured, &called, &skipped] {
        called = true;
        if (captured)
            captured->parent();
        else
            skipped = true;
    }, Qt::QueuedConnection), "queued callback registered on the live context");
    delete captured.data();
    QCoreApplication::sendPostedEvents(&context, QEvent::MetaCall);
    observe(called && skipped, "live context still receives the callback and the guard skips access");

    auto* deadContext = new QObject;
    bool cancelled = true;
    observe(QMetaObject::invokeMethod(deadContext, [&cancelled] {
        cancelled = false;
    }, Qt::QueuedConnection), "queued callback registered on a second context");
    delete deadContext;
    QCoreApplication::sendPostedEvents(nullptr, QEvent::MetaCall);
    observe(cancelled, "destroying the context removes its pending callback");
}
}

int main(int argc, char** argv)
{
    QCoreApplication app(argc, argv);
    vectorObservations();
    deferredObservations();
}
